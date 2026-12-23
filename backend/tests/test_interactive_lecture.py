"""Large interactive lesson survives the signed LMS API and isolated publication."""
import json
import os
from pathlib import Path
from unittest.mock import AsyncMock
from app.config import settings
from app.models import Course, Enrollment, EnrollmentStatus, ItemCompletion, OgeAttempt, QuizAttempt
from tests.conftest import as_user, make_user
from tests.test_lms_admin import _sig, _staff_qs

def test_interactive_source_roundtrip(client, db_session, monkeypatch):
    monkeypatch.setattr(settings, "sso_kodex_shared_secret", "interactive-fixture-secret")
    # Synthetic publication must never trigger a real portal request.
    webhook = AsyncMock()
    monkeypatch.setattr("app.services.course_admin.notify_course_webhook", webhook)
    marker = "<!-- codelab-interactive:v1 -->"
    manual_path = os.getenv("VPR_MANUAL_LESSON") or os.getenv("VPR_FILES_WORKSHOP_LESSON")
    path = manual_path or os.getenv("VPR_LESSON")
    if path:
        content = Path(path).read_text(encoding="utf-8")
    else:
        content = marker + "\n" + json.dumps({"title": "Проверка", "theory": "A" * 6_200_000}, ensure_ascii=False)
    if manual_path:
        package = json.loads(content[len(marker):])
        assert package['simulation']['kind'] == ('files-workshop-v1' if os.getenv('VPR_FILES_WORKSHOP_LESSON') else 'audio-studio-v1')
        assert package['practice'] == [] and package['exams'] == []
    else:
        assert len(content.encode()) > 6_000_000
    qs = _staff_qs()
    headers = {"X-LP-Signature": _sig("lp-user-1")}
    made = client.post(f"/api/lms-admin/courses?{qs}", json={"title": "Interactive isolated test"}, headers=headers)
    assert made.status_code == 200
    cid = made.json()["id"]
    created = client.post(f"/api/lms-admin/courses/{cid}/items?{qs}&publish=false", json={"type":"theory","title":"Draft","content":content},headers=headers)
    assert created.status_code == 200
    iid=created.json()["id"]
    assert created.json()["content"] == content
    detail=client.get(f"/api/lms-admin/items/{iid}?{qs}",headers=headers)
    assert detail.status_code == 200 and detail.json()["content"] == content
    payload=json.loads(content[len(marker):])
    payload['title'] += ' - test revision'
    revised=marker + '\n' + json.dumps(payload,ensure_ascii=False)
    assert revised != content
    saved=client.put(f"/api/lms-admin/items/{iid}?{qs}&publish=false",json={"content":revised},headers=headers)
    assert saved.status_code==200 and saved.json()["content"]==revised
    assert db_session.get(Course,cid).active_version_id is None
    detail=client.get(f"/api/lms-admin/items/{iid}?{qs}",headers=headers)
    assert detail.status_code==200 and detail.json()["content"]==revised
    pub=client.post(f"/api/lms-admin/courses/{cid}/publish?{qs}",headers=headers)
    assert pub.status_code==200
    webhook.assert_awaited_once()
    course=db_session.get(Course,cid)
    assert course.active_version_id is not None
    learner=make_user(db_session,"student")
    db_session.add(Enrollment(course_id=cid,user_id=learner.id,course_version_id=course.active_version_id,status=EnrollmentStatus.ACTIVE))
    db_session.commit()
    as_user(client,learner)
    tree=client.get(f"/api/courses/{cid}/tree")
    assert tree.status_code==200 and tree.json()[0]["content"]==revised
    assert db_session.query(QuizAttempt).count()==0
    assert db_session.query(OgeAttempt).count()==0
    assert db_session.query(ItemCompletion).count()==0