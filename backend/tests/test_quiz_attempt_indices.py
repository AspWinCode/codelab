"""The student quiz payload is indexed by authored choices, not display slots."""
from app.models import Course, Enrollment, EnrollmentStatus, Progress, QuizAttempt
from tests.conftest import as_user, make_user


def test_student_quiz_canonical_indices_preserve_attempts_and_progress(client, db_session):
    as_user(client, make_user(db_session, "methodist"))
    course = client.post("/api/courses", json={"title": "Turtle fixture"}).json()
    course_id = course["id"]
    response = client.post(f"/api/courses/{course_id}/items", json={
        "title": "Quiz", "type": "quiz", "quiz_questions": [
            {"text": "Single", "options": [
                {"text": "first", "correct": False},
                {"text": "second", "correct": True},
            ]},
            {"text": "Multiple", "options": [
                {"text": "one", "correct": True},
                {"text": "two", "correct": False},
                {"text": "three", "correct": True},
            ]},
            {"text": "Text", "kind": "short_text", "accepted_answers": ["лес"]},
        ],
    })
    assert response.status_code == 200, response.text
    item_id = response.json()["id"]
    assert client.post(f"/api/courses/{course_id}/publish").status_code == 200

    student = make_user(db_session, "student")
    version_id = db_session.get(Course, course_id).active_version_id
    db_session.add(Enrollment(course_id=course_id, course_version_id=version_id,
                             user_id=student.id, status=EnrollmentStatus.ACTIVE))
    db_session.commit()
    as_user(client, student)
    tree = f"/api/courses/{course_id}/tree"
    summaries = client.get(tree).json()
    assert summaries[0]["completed"] is False
    assert [option["correct"] for option in summaries[0]["quiz_questions"][0]["options"]] == [False, False]

    route = f"/api/courses/quizzes/{item_id}/attempts"
    correct_answers = [[1], [2, 0], "  ЛЕС  "]
    wrong_answers = [[0], [1], "море"]
    for answers, score in [(wrong_answers, 0), (correct_answers, 100), (wrong_answers, 0)]:
        attempt = client.post(route, json={"answers": answers})
        assert attempt.status_code == 200, attempt.text
        assert attempt.json()["score"] == score
    stored = db_session.query(QuizAttempt).order_by(QuizAttempt.id).all()
    assert [attempt.answers for attempt in stored] == [wrong_answers, correct_answers, wrong_answers]
    assert len(client.get(route).json()) == 3
    assert client.get(tree).json()[0]["completed"] is True
    assert db_session.query(Progress).filter_by(user_id=student.id).one().percent == 100
