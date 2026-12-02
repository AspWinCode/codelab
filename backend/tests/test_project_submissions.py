"""Проект с ручной проверкой (type=project): ученик прикрепляет файлы,
тренер смотрит/комментирует/принимает или отправляет на доработку, может
напомнить о сдаче. Ученические эндпоинты — app/routers/projects.py (cookie
через get_current_user, подменяется as_user из conftest); эндпоинты
сотрудника — app/routers/lms_admin.py (HMAC как test_lms_admin_uploads.py)."""
import hashlib
import hmac
import io
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.models import (
    AuditEvent,
    Course,
    CourseVersion,
    Enrollment,
    EnrollmentStatus,
    LearningItem,
    LearningItemType,
    User,
)

from tests.conftest import as_user, make_user


def _sig(external_ref: str) -> str:
    return hmac.new(settings.sso_kodex_shared_secret.encode(), external_ref.encode(), hashlib.sha256).hexdigest()


def _staff_qs(external_ref="lp-user-1", full_name="Иван Тренер", role="teacher"):
    return f"staff_external_ref={external_ref}&staff_full_name={full_name}&staff_role={role}"


def _staff_headers(external_ref="lp-user-1"):
    return {"X-LP-Signature": _sig(external_ref)}


def _make_published_project(db, due_at=None, embed_editor=None):
    course = Course(title="Курс с проектом")
    db.add(course)
    db.flush()
    version = CourseVersion(course_id=course.id, version_number=1, published_at=datetime.now(timezone.utc))
    db.add(version)
    db.flush()
    course.active_version_id = version.id
    item = LearningItem(
        course_version_id=version.id,
        type=LearningItemType.PROJECT,
        title="Итоговый проект",
        due_at=due_at,
        embed_editor=embed_editor,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return course, version, item


def _enroll(db, user, course, version):
    db.add(Enrollment(user_id=user.id, course_id=course.id, course_version_id=version.id, status=EnrollmentStatus.ACTIVE))
    db.commit()


def test_student_can_attach_file_submit_and_not_edit_after(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-1")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    resp = client.get(f"/api/projects/items/{item.id}/submission")
    assert resp.status_code == 200
    assert resp.json()["status"] == "draft"

    upload = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("solution.py", io.BytesIO(b"print(1)"), "text/x-python")},
    )
    assert upload.status_code == 201
    assert upload.json()["original_filename"] == "solution.py"

    submission_id = resp.json()["id"]
    submitted = client.post(f"/api/projects/submissions/{submission_id}/submit")
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "submitted"

    # Нельзя донести файл после отправки.
    again = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("extra.py", io.BytesIO(b"x"), "text/x-python")},
    )
    assert again.status_code == 409


def test_snap_project_exposes_editor_and_accepts_xml_submission(client, db_session):
    course, version, item = _make_published_project(db_session, embed_editor="snap")
    student = make_user(db_session, "student", "lp-snap-project-1")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    tree = client.get(f"/api/courses/{course.id}/tree")
    assert tree.status_code == 200
    assert tree.json()[0]["embed_editor"] == "snap"

    submission = client.get(f"/api/projects/items/{item.id}/submission")
    assert submission.status_code == 200

    upload = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("secret-door.xml", io.BytesIO(b"<project></project>"), "application/xml")},
    )
    assert upload.status_code == 201
    assert upload.json()["original_filename"] == "secret-door.xml"

    submitted = client.post(f"/api/projects/submissions/{submission.json()['id']}/submit")
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "submitted"


def test_student_sees_attached_files_after_reloading_submission(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-project-reload")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    upload = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("main.py", io.BytesIO(b"print(1)"), "text/x-python")},
    )
    assert upload.status_code == 201
    second = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("README.md", io.BytesIO(b"# project"), "text/markdown")},
    )
    assert second.status_code == 201

    reloaded = client.get(f"/api/projects/items/{item.id}/submission")
    assert reloaded.status_code == 200
    assert {f["original_filename"] for f in reloaded.json()["files"]} == {"main.py", "README.md"}


def test_project_requires_active_enrollment(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-project-no-access")
    as_user(client, student)

    assert client.get(f"/api/projects/items/{item.id}/submission").status_code == 403
    assert client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("solution.py", io.BytesIO(b"print(1)"), "text/x-python")},
    ).status_code == 403


def test_enrolled_student_can_submit_to_project_after_course_republish(client, db_session):
    """The student tree uses the active version even when enrollment records
    the version that was published when the student was assigned the course.
    """
    course, old_version, _ = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-project-old-enrollment-version")
    _enroll(db_session, student, course, old_version)

    new_version = CourseVersion(
        course_id=course.id,
        version_number=2,
        published_at=datetime.now(timezone.utc),
    )
    db_session.add(new_version)
    db_session.flush()
    course.active_version_id = new_version.id
    item = LearningItem(
        course_version_id=new_version.id,
        type=LearningItemType.PROJECT,
        title="Проект в новой версии",
    )
    db_session.add(item)
    db_session.commit()
    db_session.refresh(item)
    as_user(client, student)

    submission = client.get(f"/api/projects/items/{item.id}/submission")
    assert submission.status_code == 200

    upload = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("solution.py", io.BytesIO(b"print(1)"), "text/x-python")},
    )
    assert upload.status_code == 201


def test_student_cannot_submit_without_files(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-2")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    resp = client.get(f"/api/projects/items/{item.id}/submission")
    submission_id = resp.json()["id"]

    submitted = client.post(f"/api/projects/submissions/{submission_id}/submit")
    assert submitted.status_code == 422


def test_upload_rejects_disallowed_extension(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-3")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    resp = client.post(
        f"/api/projects/items/{item.id}/files",
        files={"file": ("virus.exe", io.BytesIO(b"MZ"), "application/octet-stream")},
    )
    assert resp.status_code == 422


def test_staff_roster_includes_students_who_never_started(client, db_session):
    """Тренер должен видеть в списке и тех, кто ещё не открывал проект —
    иначе некому слать напоминание "не забудь сдать"."""
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-4")
    _enroll(db_session, student, course, version)

    resp = client.get(
        f"/api/lms-admin/courses/{course.id}/projects/{item.id}/submissions?{_staff_qs()}",
        headers=_staff_headers(),
    )
    assert resp.status_code == 200
    rows = resp.json()
    assert len(rows) == 1
    assert rows[0]["status"] == "draft"
    assert rows[0]["student_external_ref"] == "lp-student-4"


def test_full_review_cycle_needs_revision_then_accept(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-5")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")})
    client.post(f"/api/projects/submissions/{sub_id}/submit")

    # Тренер комментирует файл и отправляет на доработку без оценки.
    file_id = client.get(f"/api/lms-admin/projects/submissions/{sub_id}?{_staff_qs()}", headers=_staff_headers()).json()["files"][0]["id"]
    comment = client.post(
        f"/api/lms-admin/projects/files/{file_id}/comments?{_staff_qs()}",
        json={"body": "Не хватает обработки ошибок"},
        headers=_staff_headers(),
    )
    assert comment.status_code == 201

    review = client.put(
        f"/api/lms-admin/projects/submissions/{sub_id}/review?{_staff_qs()}",
        json={"decision": "needs_revision", "comment": "Поправь и досдай"},
        headers=_staff_headers(),
    )
    assert review.status_code == 200
    assert review.json()["status"] == "needs_revision"

    # decision=accepted без оценки — 422 (score обязателен).
    bad_accept = client.put(
        f"/api/lms-admin/projects/submissions/{sub_id}/review?{_staff_qs()}",
        json={"decision": "accepted", "comment": "ok"},
        headers=_staff_headers(),
    )
    assert bad_accept.status_code == 422

    # Простой просмотр статуса не заводит новую попытку сам по себе.
    as_user(client, student)
    still_old = client.get(f"/api/projects/items/{item.id}/submission").json()
    assert still_old["id"] == sub_id
    assert still_old["status"] == "needs_revision"

    # Донос файла — вот что заводит новую попытку (attempt 2), не трогая старую.
    uploaded = client.post(
        f"/api/projects/items/{item.id}/files", files={"file": ("b.py", io.BytesIO(b"2"), "text/x-python")},
    )
    assert uploaded.status_code == 201
    new_sub = client.get(f"/api/projects/items/{item.id}/submission").json()
    assert new_sub["attempt_number"] == 2
    assert new_sub["id"] != sub_id
    client.post(f"/api/projects/submissions/{new_sub['id']}/submit")

    accepted = client.put(
        f"/api/lms-admin/projects/submissions/{new_sub['id']}/review?{_staff_qs()}",
        json={"decision": "accepted", "score": 95, "comment": "Отлично"},
        headers=_staff_headers(),
    )
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "accepted"
    assert accepted.json()["score"] == 95

    # История содержит первую (доработочную) попытку.
    detail = client.get(f"/api/lms-admin/projects/submissions/{new_sub['id']}?{_staff_qs()}", headers=_staff_headers()).json()
    assert len(detail["history"]) == 1
    assert detail["history"][0]["status"] == "needs_revision"


def test_reminder_marks_overdue_when_due_date_passed(client, db_session):
    past = datetime.now(timezone.utc) - timedelta(days=1)
    course, version, item = _make_published_project(db_session, due_at=past)
    student = make_user(db_session, "student", "lp-student-6")
    _enroll(db_session, student, course, version)

    rows = client.get(
        f"/api/lms-admin/courses/{course.id}/projects/{item.id}/submissions?{_staff_qs()}",
        headers=_staff_headers(),
    ).json()
    assert rows[0]["is_overdue"] is True

    remind = client.post(
        f"/api/lms-admin/projects/submissions/{rows[0]['id']}/remind?{_staff_qs()}",
        headers=_staff_headers(),
    )
    assert remind.status_code == 200


def test_student_cannot_download_others_file(client, db_session):
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-7")
    other = make_user(db_session, "student", "lp-student-8")
    _enroll(db_session, student, course, version)
    _enroll(db_session, other, course, version)

    as_user(client, student)
    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    file_id = client.post(
        f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")},
    ).json()["id"]

    as_user(client, other)
    resp = client.get(f"/api/projects/files/{file_id}/download")
    assert resp.status_code == 403


def test_downloading_own_file_is_logged(client, db_session):
    """Этап 11 (ТЗ) — логирование скачиваний приватных файлов."""
    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-9")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    file_id = client.post(
        f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")},
    ).json()["id"]

    resp = client.get(f"/api/projects/files/{file_id}/download")
    assert resp.status_code == 200

    event = db_session.query(AuditEvent).filter(AuditEvent.action == "file_download").first()
    assert event is not None
    assert event.object_type == "project_file"
    assert event.object_id == file_id
    assert event.actor_id == student.id
    assert event.meta["filename"] == "a.py"


def _capture_webhook_calls(monkeypatch):
    """Подменяет исходящий вебхук в LMS мок-функцией, которая просто
    запоминает kwargs вызова — без реального HTTP (best-effort доставка,
    см. app/services/lms_client.py), чтобы тест не зависел от сети."""
    calls: list[dict] = []

    async def fake_notify(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr("app.services.project_admin.notify_project_submission_webhook", fake_notify)
    return calls


def test_first_submission_fires_project_submitted_webhook(client, db_session, monkeypatch):
    calls = _capture_webhook_calls(monkeypatch)

    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-9")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")})
    submitted = client.post(f"/api/projects/submissions/{sub_id}/submit")
    assert submitted.status_code == 200

    assert len(calls) == 1
    call = calls[0]
    assert call["event"] == "project_submitted"
    assert call["submission_id"] == sub_id
    assert call["course_id"] == course.id
    assert call["item_id"] == item.id
    assert call["attempt_number"] == 1
    assert call["student_external_ref"] == "lp-student-9"
    assert call["submitted_at"] is not None


def test_resubmission_after_needs_revision_fires_project_resubmitted_webhook(client, db_session, monkeypatch):
    calls = _capture_webhook_calls(monkeypatch)

    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-10")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")})
    client.post(f"/api/projects/submissions/{sub_id}/submit")

    client.put(
        f"/api/lms-admin/projects/submissions/{sub_id}/review?{_staff_qs()}",
        json={"decision": "needs_revision", "comment": "Поправь и досдай"},
        headers=_staff_headers(),
    )

    as_user(client, student)
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("b.py", io.BytesIO(b"2"), "text/x-python")})
    new_sub = client.get(f"/api/projects/items/{item.id}/submission").json()
    assert new_sub["attempt_number"] == 2
    resubmitted = client.post(f"/api/projects/submissions/{new_sub['id']}/submit")
    assert resubmitted.status_code == 200

    # Первая сдача — "project_submitted", вторая (после needs_revision) —
    # "project_resubmitted", независимо от того, сколько раз возвращали.
    assert [c["event"] for c in calls] == ["project_submitted", "project_resubmitted"]
    resubmit_call = calls[1]
    assert resubmit_call["submission_id"] == new_sub["id"]
    assert resubmit_call["attempt_number"] == 2
    assert resubmit_call["student_external_ref"] == "lp-student-10"


def test_accepted_project_marks_tree_item_completed_and_updates_progress(client, db_session):
    """Регресс: раньше PROJECT вообще не учитывался в
    is_item_passed/_recompute_course_progress — зелёная отметка в дереве
    курса для принятого тренером проекта никогда не загоралась, и он не
    попадал в Progress.completed_items, даже если был единственным
    обязательным элементом курса."""
    from app.models import Progress

    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-12")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")})
    client.post(f"/api/projects/submissions/{sub_id}/submit")

    def tree_item():
        tree = client.get(f"/api/courses/{course.id}/tree").json()
        return next(n for n in tree if n["id"] == item.id)

    # Отправлено, но ещё не проверено — не должно считаться пройденным
    # (простая отправка не равна прохождению).
    assert tree_item()["completed"] is False

    accepted = client.put(
        f"/api/lms-admin/projects/submissions/{sub_id}/review?{_staff_qs()}",
        json={"decision": "accepted", "score": 90, "comment": "Хорошая работа"},
        headers=_staff_headers(),
    )
    assert accepted.status_code == 200

    assert tree_item()["completed"] is True

    progress = db_session.query(Progress).filter(Progress.user_id == student.id, Progress.course_id == course.id).first()
    assert progress is not None
    assert progress.completed_items == 1
    assert progress.percent == 100.0


def test_webhook_failure_does_not_break_submit(client, db_session, monkeypatch):
    """Best-effort доставка (см. README/запрос): отказ вебхука (любого рода,
    не только HTTP-ошибка) не должен ломать сам сценарий сдачи — ученик
    всё равно должен увидеть submitted."""
    async def failing_notify(**kwargs):
        raise RuntimeError("LMS недоступен")

    monkeypatch.setattr("app.services.project_admin.notify_project_submission_webhook", failing_notify)

    course, version, item = _make_published_project(db_session)
    student = make_user(db_session, "student", "lp-student-11")
    _enroll(db_session, student, course, version)
    as_user(client, student)

    sub_id = client.get(f"/api/projects/items/{item.id}/submission").json()["id"]
    client.post(f"/api/projects/items/{item.id}/files", files={"file": ("a.py", io.BytesIO(b"1"), "text/x-python")})

    submitted = client.post(f"/api/projects/submissions/{sub_id}/submit")
    assert submitted.status_code == 200
    assert submitted.json()["status"] == "submitted"
