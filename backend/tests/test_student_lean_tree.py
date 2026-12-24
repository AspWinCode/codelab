"""Student metadata tree and on-demand authorized content."""
from datetime import datetime, timezone
from time import perf_counter

from sqlalchemy import event

from app.deps import get_current_user
from app.models import (Course, CourseStatus, CourseVersion, Enrollment, EnrollmentStatus,
                        ItemCompletion, LearningItem, LearningItemType)
from tests.conftest import as_user, make_user


def _course(db, student, *, title="Course", owner=None):
    course = Course(title=title, status=CourseStatus.PUBLISHED,
                    created_by_id=owner.id if owner else None)
    db.add(course); db.flush()
    version = CourseVersion(course_id=course.id, version_number=1,
                            published_at=datetime.now(timezone.utc))
    db.add(version); db.flush()
    course.active_version_id = version.id
    if student:
        db.add(Enrollment(course_id=course.id, course_version_id=version.id,
                          user_id=student.id, status=EnrollmentStatus.ACTIVE))
    db.flush()
    return course, version


def _item(db, version, kind=LearningItemType.THEORY, **data):
    item = LearningItem(course_version_id=version.id, type=kind, title=data.pop("title", "Lesson"), **data)
    db.add(item); db.flush()
    return item


def _flat(tree):
    return {item["id"]: item for root in tree for item in [root, *_flat(root["children"]).values()]}


def test_lean_tree_is_small_and_sql_never_selects_heavy_fields(client, db_session):
    student = make_user(db_session, "student")
    course, version = _course(db_session, student)
    # Model the real 465-node, 43 MiB published course, including parents.
    content = "X" * 102_000
    for n in range(10):
        root = _item(db_session, version, LearningItemType.MODULE, title=f"Module {n}", position=n)
        for k in range(45 if n < 5 else 46):
            _item(db_session, version, parent_id=root.id, content=content, position=k, title=f"Lesson {n}-{k}")
    db_session.commit()
    course_id = course.id
    as_user(client, student)
    db_session.expire_all()
    statements = []
    def capture(conn, cursor, statement, params, context, executemany):
        statements.append(statement.lower())
    engine = db_session.get_bind()
    event.listen(engine, "before_cursor_execute", capture)
    try:
        start = perf_counter()
        response = client.get(f"/api/courses/{course_id}/tree?lean=true")
        elapsed = perf_counter() - start
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert response.status_code == 200, response.text
    nodes = _flat(response.json())
    assert len(nodes) == 465
    assert len(response.content) < 400_000
    assert all(n["is_lean"] and n["content"] is None and n["steps"] is None
               and n["quiz_questions"] is None and n["oge_answer"] is None for n in nodes.values())
    for query in statements:
        if query.startswith("select"):
            assert all(f"learning_items.{field}" not in query for field in ("content", "steps", "quiz_questions", "oge_answer")), query
    assert elapsed < 5  # broad bound, performance regression guard without fragile exact timing
    print(f"Lean response: {len(response.content)} bytes, {elapsed:.3f}s for 465 nodes / >43 MiB source")
    leaf = next(n for n in nodes.values() if n["type"] == "theory")
    detail = client.get(f"/api/courses/{course_id}/items/{leaf['id']}/student")
    assert detail.status_code == 200, detail.text
    assert detail.json()["content"] == content and detail.json()["is_lean"] is False


def test_detail_preserves_progress_answers_and_enrollment(client, db_session):
    student = make_user(db_session, "student")
    stranger = make_user(db_session, "student", "other-student")
    staff = make_user(db_session, "methodist")
    course, version = _course(db_session, student, owner=staff)
    other, other_ver = _course(db_session, stranger, title="Other")
    root = _item(db_session, version, LearningItemType.MODULE)
    first = _item(db_session, version, content="<p>First</p>", parent_id=root.id)
    prereq = _item(db_session, version, content="Prerequisite")
    quiz = _item(db_session, version, LearningItemType.QUIZ, parent_id=root.id,
                 quiz_questions=[{"text":"Q","options":[{"text":"right","correct":True},
                                                           {"text":"wrong","correct":False}]},
                                 {"text":"Free", "kind":"short_text", "accepted_answers":["secret"]}])
    oge = _item(db_session, version, LearningItemType.OGE_TASK, oge_answer={"answer":"secret"},
                content="Task")
    locked = _item(db_session, version, content="Locked", unlock_rules={"after_item_id":prereq.id})
    unlocked = _item(db_session, version, content="Unlocked", unlock_rules={"after_item_id":first.id})
    archived = _item(db_session, version, content="Archived", is_archived=True)
    foreign = _item(db_session, other_ver, content="Foreign")
    old_version = CourseVersion(course_id=course.id, version_number=2)
    db_session.add(old_version); db_session.flush()
    draft = _item(db_session, old_version, content="Draft")
    db_session.add(ItemCompletion(user_id=student.id, item_id=first.id)); db_session.commit()
    base = f"/api/courses/{course.id}"
    def detail(item): return client.get(f"{base}/items/{item.id}/student")
    as_user(client, student)
    lean = _flat(client.get(base+"/tree?lean=true").json())
    full = _flat(client.get(base+"/tree").json())
    assert set(lean) == set(full)
    assert first.id in lean and lean[first.id]["completed"] and lean[first.id]["is_lean"]
    assert full[first.id]["content"] == "<p>First</p>" and not full[first.id]["is_lean"]
    assert detail(first).json()["completed"] is True
    assert not lean[locked.id]["unlocked"] and lean[unlocked.id]["unlocked"]
    assert detail(locked).status_code == 403
    assert detail(unlocked).json()["content"] == "Unlocked"
    q = detail(quiz).json()["quiz_questions"]
    assert all(not option["correct"] for option in q[0]["options"])
    assert q[1]["accepted_answers"] == []
    assert detail(oge).json()["oge_answer"] is None
    assert detail(archived).status_code == detail(foreign).status_code == detail(draft).status_code == 404
    as_user(client, stranger)
    assert client.get(base+"/tree?lean=true").status_code == 403
    assert detail(first).status_code == 403
    as_user(client, staff)
    assert detail(first).status_code == 403
    staff_tree = client.get(base+"/tree?lean=true")
    assert staff_tree.status_code == 200, staff_tree.text
    assert all(not n["is_lean"] for n in _flat(staff_tree.json()).values())
    preview = client.get(base+"/preview-tree")
    assert preview.status_code == 200 and all(not n["is_lean"] for n in _flat(preview.json()).values())
    client.app.dependency_overrides.pop(get_current_user)
    assert client.get(base+"/tree?lean=true").status_code == detail(first).status_code == 401


def test_lean_turtle_aliases_and_old_enrollment_follow_active_version(client, db_session):
    student = make_user(db_session, "student")
    course, old = _course(db_session, student)
    old_task = _item(db_session, old, LearningItemType.TURTLE_TASK,
                     title="Old turtle", steps=[{"title":"Old", "content":"Old"}])
    new = CourseVersion(course_id=course.id, version_number=2,
                        published_at=datetime.now(timezone.utc))
    db_session.add(new); db_session.flush()
    course.active_version_id = new.id
    active = _item(db_session, new, LearningItemType.TURTLE_TASK,
                   source_item_id=old_task.id, steps=[{"title":"Current", "content":"Draw"}])
    db_session.commit()
    as_user(client, student)
    base = f"/api/courses/{course.id}"
    tree = client.get(base+"/tree?lean=true").json()
    assert tree[0]["id"] == active.id and tree[0]["turtle_draft_aliases"] == [old_task.id]
    assert tree[0]["steps"] is None
    response = client.get(f"{base}/items/{active.id}/student")
    assert response.status_code == 200 and response.json()["turtle_draft_aliases"] == [old_task.id]
    assert response.json()["steps"][0]["content"] == "Draw"
    assert client.get(f"{base}/items/{old_task.id}/student").status_code == 404
    enrollment = db_session.query(Enrollment).filter_by(user_id=student.id,course_id=course.id).one()
    enrollment.status = EnrollmentStatus.REVOKED;db_session.commit()
    assert client.get(base+"/tree?lean=true").status_code == 403
    assert client.get(f"{base}/items/{active.id}/student").status_code == 403
