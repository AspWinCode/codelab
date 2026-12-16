from app.models import LearningItem
from app.services.course_admin import MAX_TURTLE_DRAFT_ALIASES
from tests.conftest import as_user, make_user


def test_turtle_aliases_follow_published_lineage_only(client, db_session, monkeypatch):
    async def skip_webhook(*args, **kwargs):
        return None

    monkeypatch.setattr("app.services.course_admin.notify_course_webhook", skip_webhook)
    staff = make_user(db_session, "methodist")
    student = make_user(db_session, "student")

    def create_course(title):
        as_user(client, staff)
        return client.post("/api/courses", json={"title": title}).json()["id"]

    def add(course_id, title, type, **fields):
        response = client.post(f"/api/courses/{course_id}/items", json={"title": title, "type": type, **fields})
        assert response.status_code == 200, response.text
        return response.json()["id"]

    def read(course_id, user, endpoint="tree"):
        as_user(client, user)
        response = client.get(f"/api/courses/{course_id}/{endpoint}")
        assert response.status_code == 200, response.text
        return {node["title"]: node for node in response.json()}

    def publish(course_id):
        as_user(client, staff)
        response = client.post(f"/api/courses/{course_id}/publish")
        assert response.status_code == 200, response.text

    course_id = create_course("Turtle")
    title = "Draw a house"
    project = "Design a project"
    steps = [{"title": "Draw", "content": "Draw a line"}]
    practice_id = add(course_id, title, "turtle_task", steps=steps)
    project_id = add(course_id, project, "project", embed_editor="turtle")
    snap_id = add(course_id, "Snap", "project", embed_editor="snap")
    publish(course_id)
    first = read(course_id, student)
    assert first[title]["id"] == practice_id
    assert first[project]["id"] == project_id
    assert all(not node["turtle_draft_aliases"] for node in first.values())

    draft = read(course_id, staff)
    response = client.put(f"/api/courses/items/{draft[title]['id']}", json={
        "steps": [{"title": "Draw", "content": "Draw a line and check its length"}],
    })
    assert response.status_code == 200, response.text
    preview = read(course_id, staff, "preview-tree")
    assert not preview[title]["turtle_draft_aliases"]

    publish(course_id)
    second = read(course_id, student)
    second_practice_id = second[title]["id"]
    second_project_id = second[project]["id"]
    assert second_practice_id != practice_id
    assert second_project_id != project_id
    assert second[title]["turtle_draft_aliases"] == [practice_id]
    assert second[project]["turtle_draft_aliases"] == [project_id]
    assert not second["Snap"]["turtle_draft_aliases"]
    assert second[title]["steps"][0]["content"] == "Draw a line and check its length"

    publish(course_id)
    third = read(course_id, student)
    assert third[title]["turtle_draft_aliases"] == [second_practice_id, practice_id]
    assert third[project]["turtle_draft_aliases"] == [second_project_id, project_id]
    assert not third["Snap"]["turtle_draft_aliases"]

    # A bad lineage reference cannot cross courses, use a draft, or cross editor kinds.
    foreign_id = create_course("Another course")
    foreign_item = add(foreign_id, "Foreign practice", "turtle_task", steps=steps)
    publish(foreign_id)
    staff_draft = read(course_id, staff)
    third_id = third[title]["id"]
    for incompatible_id in (foreign_item, staff_draft[title]["id"], snap_id, project_id):
        db_session.get(LearningItem, third_id).source_item_id = incompatible_id
        db_session.commit()
        assert not read(course_id, student)[title]["turtle_draft_aliases"]

    db_session.get(LearningItem, third_id).source_item_id = second_practice_id
    db_session.commit()
    observed = [practice_id, second_practice_id, third_id]
    for _ in range(MAX_TURTLE_DRAFT_ALIASES + 1):
        publish(course_id)
        response = read(course_id, student)[title]
        assert response["turtle_draft_aliases"] == list(reversed(observed[-MAX_TURTLE_DRAFT_ALIASES:]))
        observed.append(response["id"])
