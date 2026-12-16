"""Этап 5 (ТЗ): предпросмотр черновика курса «как ученик» — та же сборка
дерева, что видит студент, но по черновику, и проверка ответов без
сохранения попытки/прогресса."""
from app.models import Course, Enrollment, EnrollmentStatus, ItemCompletion, OgeAttempt, QuizAttempt, LearningItem
from tests.conftest import as_user, make_user
from app.services.progress import compute_progress_for_lms


def test_preview_tree_shows_draft_in_student_shape(client, db_session):
    methodist = make_user(db_session, "methodist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "C"}).json()

    client.post(f"/api/courses/{course['id']}/items", json={
        "type": "oge_task", "title": "ОГЭ", "content": "Условие", "oge_answer": "12",
    })

    # Черновик ещё не опубликован — обычное /tree для студента вернуло бы 404.
    tree = client.get(f"/api/courses/{course['id']}/preview-tree").json()
    assert len(tree) == 1
    assert tree[0]["type"] == "oge_task"
    assert tree[0]["unlocked"] is True
    assert tree[0]["completed"] is False
    # Student-форма: правильный ответ не должен уходить в теле ответа.
    assert tree[0]["oge_answer"] is None


def test_preview_check_oge_does_not_create_attempt_or_progress(client, db_session):
    methodist = make_user(db_session, "methodist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "C"}).json()

    item = client.post(f"/api/courses/{course['id']}/items", json={
        "type": "oge_task", "title": "ОГЭ", "content": "Условие", "oge_answer": "12",
    }).json()

    resp = client.post(f"/api/courses/{course['id']}/oge/{item['id']}/preview-check", json={"answer": "12"})
    assert resp.status_code == 200
    assert resp.json()["is_correct"] is True

    resp = client.post(f"/api/courses/{course['id']}/oge/{item['id']}/preview-check", json={"answer": "13"})
    assert resp.json()["is_correct"] is False

    assert db_session.query(OgeAttempt).count() == 0


def test_preview_check_quiz_does_not_create_attempt(client, db_session):
    methodist = make_user(db_session, "methodist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "C"}).json()

    item = client.post(f"/api/courses/{course['id']}/items", json={
        "type": "quiz", "title": "Тест",
        "quiz_questions": [{"text": "?", "options": [{"text": "A", "correct": True}, {"text": "B", "correct": False}]}],
    }).json()

    resp = client.post(f"/api/courses/{course['id']}/quiz/{item['id']}/preview-check", json={"answers": [[0]]})
    assert resp.json()["score"] == 100.0

    assert db_session.query(QuizAttempt).count() == 0


def test_short_text_quiz_accepts_normalized_answer_without_leaking_key(client, db_session):
    methodist = make_user(db_session, "methodist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "C"}).json()

    item = client.post(f"/api/courses/{course['id']}/items", json={
        "type": "quiz", "title": "Выходной билет",
        "quiz_questions": [{
            "text": "Как называется последовательность команд?",
            "kind": "short_text",
            "accepted_answers": ["Алгоритм"],
        }],
    }).json()

    # В student-дереве эталон ответа не раскрывается.
    preview_tree = client.get(f"/api/courses/{course['id']}/preview-tree").json()
    question = preview_tree[0]["quiz_questions"][0]
    assert question["accepted_answers"] == []

    # Для короткого ответа не важны регистр и пробелы по умолчанию.
    preview = client.post(
        f"/api/courses/{course['id']}/quiz/{item['id']}/preview-check",
        json={"answers": [" а л г о р и т м "]},
    )
    assert preview.status_code == 200
    assert preview.json()["score"] == 100.0

    wrong = client.post(
        f"/api/courses/{course['id']}/quiz/{item['id']}/preview-check",
        json={"answers": ["Программа"]},
    )
    assert wrong.json()["score"] == 0.0


def test_student_problem_includes_hints_without_reference_solution(client, db_session):
    methodist = make_user(db_session, "methodist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "Курс с подсказкой"}).json()
    task = client.post(f"/api/courses/{course['id']}/tasks", json={
        "title": "Задача с подсказкой",
        "statement": "Напечатайте число",
        "hints": ["Сначала определите тип данных", "Проверьте формат вывода"],
        "reference_solution": "print(42)",
        "tests": [{"input": "", "expected": "42\n"}],
    }).json()

    student = make_user(db_session, "student", external_ref="student-hints")
    as_user(client, student)
    response = client.get(f"/api/courses/problems/{task['id']}")
    assert response.status_code == 200
    body = response.json()
    assert body["hints"] == ["Сначала определите тип данных", "Проверьте формат вывода"]
    assert "reference_solution" not in body


def test_step_checks_are_saved_per_student_and_validated(client, db_session):
    methodist = make_user(db_session, "methodist")
    student = make_user(db_session, "student", external_ref="student-step-checks")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "Курс с чек-листом"}).json()
    client.post(f"/api/courses/{course['id']}/items", json={
        "type": "snap_task", "title": "Собери сцену", "position": 0,
        "steps": [{"title": "Добавить спрайт", "content": "..."}, {"title": "Запустить", "content": "..."}],
    })
    assert client.post(f"/api/courses/{course['id']}/publish").status_code == 200
    course_row = db_session.query(Course).filter(Course.id == course["id"]).one()
    published_item = db_session.query(LearningItem).filter(
        LearningItem.course_version_id == course_row.active_version_id,
    ).one()
    db_session.add(Enrollment(
        user_id=student.id, course_id=course["id"],
        course_version_id=course_row.active_version_id, status=EnrollmentStatus.ACTIVE,
    ))
    db_session.commit()

    as_user(client, student)
    response = client.get(f"/api/courses/{course['id']}/items/{published_item.id}/step-checks")
    assert response.json() == {"checks": [False, False]}
    response = client.put(
        f"/api/courses/{course['id']}/items/{published_item.id}/step-checks",
        json={"step_index": 1, "checked": True},
    )
    assert response.json() == {"checks": [False, True]}
    assert db_session.query(ItemCompletion).one().step_checks == [False, True]
    invalid = client.put(
        f"/api/courses/{course['id']}/items/{published_item.id}/step-checks",
        json={"step_index": 2, "checked": True},
    )
    assert invalid.status_code == 422


def test_lms_progress_includes_checklist_steps_without_code_submissions(client, db_session):
    methodist = make_user(db_session, "methodist")
    student = make_user(db_session, "student", external_ref="student-lms-checklist")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "Snap-прогресс"}).json()
    client.post(f"/api/courses/{course['id']}/items", json={
        "type": "snap_task", "title": "Мини-игра", "position": 0,
        "steps": [{"title": "Сцена", "content": "..."}, {"title": "Скрипт", "content": "..."}],
    })
    assert client.post(f"/api/courses/{course['id']}/publish").status_code == 200
    course_row = db_session.query(Course).filter(Course.id == course["id"]).one()
    item = db_session.query(LearningItem).filter(LearningItem.course_version_id == course_row.active_version_id).one()
    db_session.add(Enrollment(
        user_id=student.id, course_id=course["id"], course_version_id=course_row.active_version_id,
        status=EnrollmentStatus.ACTIVE,
    ))
    db_session.add(ItemCompletion(user_id=student.id, item_id=item.id, step_checks=[True, False]))
    db_session.commit()

    progress = compute_progress_for_lms(db_session, student)
    assert progress["checklist_steps_total"] == 2
    assert progress["checklist_steps_done"] == 1
    assert progress["courses"][0]["checklist_steps_done"] == 1


def test_lms_progress_includes_oge_tasks_and_attempts(client, db_session):
    methodist = make_user(db_session, "methodist")
    student = make_user(db_session, "student", external_ref="student-lms-oge")
    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "ОГЭ-прогресс"}).json()
    client.post(f"/api/courses/{course['id']}/items", json={
        "type": "oge_task", "title": "Задание 1", "position": 0,
        "content": "Ответ", "oge_answer": "42",
    })
    client.post(f"/api/courses/{course['id']}/publish")
    course_row = db_session.query(Course).filter(Course.id == course["id"]).one()
    item = db_session.query(LearningItem).filter(LearningItem.course_version_id == course_row.active_version_id).one()
    db_session.add(Enrollment(
        user_id=student.id, course_id=course["id"], course_version_id=course_row.active_version_id,
        status=EnrollmentStatus.ACTIVE,
    ))
    db_session.add(OgeAttempt(user_id=student.id, item_id=item.id, answer="42", score=100))
    db_session.commit()

    progress = compute_progress_for_lms(db_session, student)
    course_progress = progress["courses"][0]
    assert course_progress["tasks_total"] == 1
    assert course_progress["tasks_solved"] == 1
    assert course_progress["items"][0]["type"] == "oge_task"
    assert course_progress["items"][0]["attempts"] == 1
    assert course_progress["items"][0]["completed"] is True


def test_preview_check_rejects_item_from_another_course(client, db_session):
    methodist = make_user(db_session, "methodist")
    other = make_user(db_session, "methodist", external_ref="lp-other")

    as_user(client, other)
    other_course = client.post("/api/courses", json={"title": "Чужой курс"}).json()
    other_item = client.post(f"/api/courses/{other_course['id']}/items", json={
        "type": "oge_task", "title": "ОГЭ", "content": "Условие", "oge_answer": "99",
    }).json()

    as_user(client, methodist)
    course = client.post("/api/courses", json={"title": "Мой курс"}).json()

    resp = client.post(f"/api/courses/{course['id']}/oge/{other_item['id']}/preview-check", json={"answer": "99"})
    assert resp.status_code == 404
