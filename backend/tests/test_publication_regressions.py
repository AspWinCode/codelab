"""Regression cases for draft isolation, publication, progress and reporting."""
import asyncio

import pytest
from app.models import (
    Course, EgeAttempt, Enrollment, EnrollmentStatus, ItemCompletion,
    LearningItem, Notification, NotificationType, OgeAttempt, Progress, QuizAttempt,
)
from app.services import course_admin as admin
from app.services.analytics import course_overview
from app.services.progress_calc import _recompute_course_progress
from tests.conftest import as_user, make_user


@pytest.fixture
def course(client, db_session):
    as_user(client, make_user(db_session, "methodist"))
    cid = client.post("/api/courses", json={"title": "C"}).json()["id"]
    return db_session.get(Course, cid)


def add(client, course, kind, **fields):
    response = client.post(f"/api/courses/{course.id}/items", json={"type": kind, "title": kind, **fields})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def publish(client, course):
    response = client.post(f"/api/courses/{course.id}/publish")
    assert response.status_code == 200, response.text


def test_two_saves_keep_draft_and_checker(client, db_session, course):
    iid = add(client, course, "oge_task", content="Q", oge_answer={
        "answer": "42", "accepted_answers": ["XLII"], "explanation": "why", "checker": "integer",
    })
    for change in ({"title": "New"}, {"oge_answer": "43"}):
        response = client.put(f"/api/courses/items/{iid}", json=change)
        assert response.status_code == 200
        assert response.json()["id"] == iid
    assert course.active_version_id is None
    answer = db_session.get(LearningItem, iid).oge_answer
    assert answer["answer"] == "43" and answer["checker"] == "integer"
    assert answer["accepted_answers"] == ["XLII"] and answer["explanation"] == "why"


def test_service_rejects_invalid_publication(client, db_session, course):
    from fastapi import HTTPException
    add(client, course, "theory", unlock_rules={"after_item_id": 999})
    with pytest.raises(HTTPException) as exc:
        asyncio.run(admin.publish_course(db_session, course.id, None))
    assert exc.value.status_code == 422
    assert course.active_version_id is None


def test_theory_unlock_and_clone(client, db_session, course):
    uid = make_user(db_session, "student").id
    first = add(client, course, "theory")
    add(client, course, "theory", unlock_rules={"after_item_id": first}, position=1)
    publish(client, course)
    assert not admin.get_draft_status(db_session, course.id)["has_unpublished_changes"]
    db_session.add(ItemCompletion(user_id=uid, item_id=first))
    db_session.commit()
    publish(client, course)
    items = db_session.query(LearningItem).filter_by(course_version_id=course.active_version_id).order_by(LearningItem.position).all()
    assert items[1].unlock_rules["after_item_id"] == items[0].id
    assert admin.build_student_tree(db_session, uid, items)[1].unlocked
    assert not admin.build_student_tree(db_session, uid + 1, items)[1].unlocked


@pytest.mark.parametrize("kind,model", [("oge_task", OgeAttempt), ("ege_task", EgeAttempt), ("quiz", QuizAttempt)])
def test_republish_preserves_results(client, db_session, course, kind, model):
    fields = {"quiz_questions": [{"text": "Q", "options": []}]} if kind == "quiz" else {"oge_answer": "42"}
    iid = add(client, course, kind, content="Q", **fields)
    publish(client, course)
    uid = make_user(db_session, "student").id
    enrollment = Enrollment(course_id=course.id, course_version_id=course.active_version_id, user_id=uid,
                            last_item_id=iid, status=EnrollmentStatus.ACTIVE)
    attempt = model(user_id=uid, item_id=iid, score=100, **({"answers": [[]]} if kind == "quiz" else {"answer": "42"}))
    db_session.add_all([enrollment, attempt])
    db_session.commit()
    publish(client, course)
    assert enrollment.course_version_id == course.active_version_id
    assert enrollment.last_item_id == attempt.item_id != iid
    assert db_session.query(model).count() == 1
    progress = db_session.query(Progress).filter_by(user_id=uid).one()
    assert (progress.completed_items, progress.total_items, progress.percent) == (1, 1, 100)
    item = db_session.get(LearningItem, attempt.item_id)
    item.is_archived = True
    db_session.commit()
    _recompute_course_progress(db_session, enrollment)
    assert progress.total_items == 0


def test_new_score_after_publish_and_changed_question(client, db_session, course):
    add(client, course, "oge_task", content="Q", oge_answer="42")
    publish(client, course)
    uid = make_user(db_session, "student").id
    db_session.add(Enrollment(course_id=course.id, user_id=uid, status=EnrollmentStatus.ACTIVE,
                              course_version_id=course.active_version_id))
    db_session.commit()
    publish(client, course)
    item = db_session.query(LearningItem).filter_by(course_version_id=course.active_version_id).one()
    admin.submit_oge_attempt(db_session, item.id, uid, "42")
    assert db_session.query(Progress).one().percent == 100
    draft = admin.get_draft_version(db_session, course.id)
    db_session.query(LearningItem).filter_by(course_version_id=draft.id).one().content = "Other question"
    db_session.commit()
    publish(client, course)
    assert db_session.query(Progress).one().percent == 0
    assert db_session.query(OgeAttempt).one().item_id == item.id


def test_overview_uses_active_cohort(client, db_session, course):
    for n, status in enumerate([EnrollmentStatus.ACTIVE, EnrollmentStatus.REVOKED, EnrollmentStatus.ACTIVE]):
        uid = make_user(db_session, "student", str(n)).id
        db_session.add(Enrollment(course_id=course.id, user_id=uid, status=status))
        if n < 2:
            db_session.add(Progress(course_id=course.id, user_id=uid, total_items=1, completed_items=1, percent=100))
    db_session.commit()
    result = course_overview(db_session, course.id)
    assert result["completion_percent"] == result["avg_score"] == result["median_score"] == 50


def test_unread_beyond_first_page(client, db_session):
    student = make_user(db_session, "student")
    as_user(client, student)
    for n in range(51):
        db_session.add(Notification(user_id=student.id, title=str(n), type=NotificationType.COURSE_ASSIGNED, is_read=n != 0))
    db_session.commit()
    url = "/api/me/notifications"
    assert len(client.get(url).json()) == 50
    assert client.get(url + "/unread-count").json() == {"count": 1}
    older = client.get(url + "?offset=50").json()
    assert len(older) == 1 and older[0]["title"] == "0"
    assert client.put(f"{url}/{older[0]['id']}/read").status_code == 200
    assert client.get(url + "/unread-count").json() == {"count": 0}


@pytest.mark.parametrize("exam", ["oge", "ege"])
def test_hidden_scores_and_legacy_enrollment(client, db_session, course, exam):
    add(client, course, exam + "_task", content="Q", oge_answer="42",
        oge_show_result_immediately=False, oge_show_correct_answer=True)
    publish(client, course)
    previous = course.active_version_id
    publish(client, course)
    student = make_user(db_session, "student")
    en = Enrollment(course_id=course.id, course_version_id=previous, user_id=student.id, status=EnrollmentStatus.ACTIVE)
    db_session.add(en)
    db_session.commit()
    item = db_session.query(LearningItem).filter_by(course_version_id=course.active_version_id).one()
    as_user(client, student)
    url = f"/api/courses/{exam}/{item.id}/attempts"
    result = client.post(url, data={"answer": "42"})
    assert result.status_code == 200, result.text
    for attempt in (result.json(), client.get(url).json()[0]):
        assert attempt["score"] is None and attempt["correct_answer"] is None
    assert en.course_version_id == course.active_version_id
    assert db_session.query(Progress).one().percent == 100
    assert not client.get(f"/api/courses/{course.id}/tree").json()[0]["completed"]


def test_preexisting_stale_prerequisite_repaired_by_lineage(client, db_session, course):
    original = add(client, course, "theory")
    add(client, course, "theory", position=1, unlock_rules={"after_item_id": original})
    publish(client, course)
    publish(client, course)
    draft = admin.get_draft_version(db_session, course.id)
    first, second = db_session.query(LearningItem).filter_by(course_version_id=draft.id).order_by(LearningItem.position)
    second.unlock_rules = {"after_item_id": original}
    uid = make_user(db_session, "student").id
    db_session.add(ItemCompletion(user_id=uid, item_id=first.id))
    db_session.commit()
    assert admin.build_student_tree(db_session, uid, [first, second])[1].unlocked
    assert not admin.build_student_tree(db_session, uid+1, [first, second])[1].unlocked
    assert second.unlock_rules["after_item_id"] == original
    publish(client, course)
    assert second.unlock_rules["after_item_id"] == first.id
