"""Synthetic API fixtures: version, authorization, CAS, and practice-only results."""
from datetime import datetime, timezone
import copy
import json
from pathlib import Path
import os

import pytest
from app.models import Course, CourseStatus, CourseVersion, Enrollment, EnrollmentStatus, InteractiveProgress, ItemCompletion, LearningItem, LearningItemType, Progress, QuizAttempt
from app.services.interactive_progress import MARKER, parse_definition, summarize_interactive_progress
from tests.conftest import as_user, make_user


def lesson():
    return {
        "title": "Interactive practice", "theory": "<p>Text</p>", "guided": "", "projectIntro": "", "rubric": ["Explain"],
        "practice": [
            {"id": "one", "title": "Pick", "type": "single", "options": ["Bad", "Good"], "answer": 1, "hints": ["Hint", "Hint 2"]},
            {"id": "multi", "title": "Multiple", "type": "multi", "options": ["a", "b", "c"], "answer": [0, 2]},
            {"id": "digits", "title": "Digits", "type": "digits", "options": ["a", "b", "c"], "answer": "13"},
        ],
        "project": [{"id": "match", "title": "Match", "type": "match", "prompts": ["First", "Second"], "optionsByRow": [["a", "b"], ["c", "d"]], "answer": [0, 1]}],
        "exams": [[{"id": "exam", "title": "Exam", "type": "single", "options": ["a", "b"], "answer": 0, "topic": "Theory"}]],
        "simulation": {"kind": "audio-studio-v1", "title": "Studio", "goal": "Record and play sound", "duration": 78, "pauseStart": 30, "pauseEnd": 39,
            "devices": [{"id": k, "label": label, "description": label, "required": req} for k,label,req in [("mic","Mic",True),("speaker","Speaker",True),("printer","Printer",False)]],
            "blocks": [{"id": f"b{i}", "action": f"Step {i}", "tool": "tool", "result": "result"} for i in range(4)]},
    }


def body(definition=None):
    return MARKER + "\n" + json.dumps(definition or lesson(), ensure_ascii=False)


def add_version(db, course, n, *, published=True, source=None, content=None):
    version = CourseVersion(course_id=course.id, version_number=n, published_at=datetime.now(timezone.utc) if published else None)
    db.add(version); db.flush()
    item = LearningItem(course_version_id=version.id, type=LearningItemType.THEORY, title="Lecture", content=content if content is not None else body(), source_item_id=source.id if source else None)
    db.add(item); db.flush()
    if published:
        course.active_version_id = version.id
    db.commit()
    return version, item


def add_course(db):
    course = Course(title="Practice", status=CourseStatus.PUBLISHED)
    db.add(course); db.flush()
    version, item = add_version(db, course, 1)
    return course, version, item


def enroll(db, user, course, version):
    e = Enrollment(user_id=user.id, course_id=course.id, course_version_id=version.id, status=EnrollmentStatus.ACTIVE)
    db.add(e); db.commit(); return e


def route(item):
    return f"/api/courses/interactive/{item.id}/progress"


def write(client, item, read, state):
    return client.put(route(item), json={"learner_id": read["learner_id"], "revision": read["revision"], "generation": read["generation"], "state": state})


def studio(*, stage=4, selected=None, order=None, partial=True, cut=True):
    return {"stage": stage, "selected": selected if selected is not None else ["mic", "speaker"], "order": order if order is not None else ["b0", "b1", "b2", "b3"],
            "start": "30", "end": "39", "cut": cut, "minutes": "1", "seconds": "9", "total": "78", "volume": True, "output": True, "partialChecked": partial, "observed": True}


def test_learner_wrong_correct_hint_stage_and_controls_no_official_grade(client, db_session):
    db = db_session; course, version, item = add_course(db)
    pupil = make_user(db, "student"); enroll(db, pupil, course, version); as_user(client, pupil)
    initial = client.get(route(item)); assert initial.status_code == 200
    r = initial.json(); assert r["generation"] == 0 and r["state"] is None and r["learner_id"] == pupil.id and r["course_version_id"] == version.id
    assert db.query(InteractiveProgress).count() == 0
    wrong_studio = studio(selected=["mic", "printer"])
    s = {"answers": {"one": 0, "multi": [2,0], "digits": "13", "match": [0,None], "exam":1}, "attempts": {"one":1,"multi":1,"digits":1}, "checkedAnswers": {"one":0,"multi":[2,0],"digits":"13"},
         "passed": {"one":True}, "hints":{"one":1}, "examFinished":True, "examScore":1, "studio":wrong_studio,"studioAttempts":{"0":1},"studioMistakes":{"0":wrong_studio}, "projectDraft":"First try", "rubric":[0]}
    first = write(client,item,r,s); assert first.status_code == 200, first.text
    result = first.json(); saved = result["state"]
    assert result["generation"] == 1 and not saved["passed"]["one"] and saved["passed"]["multi"] and saved["passed"]["digits"]
    assert saved["mistakes"]["one"] == 0 and saved["examScore"] == 0 and saved["examMiss"] == ["Theory"] and saved["studio"]["stage"] == 0
    report = summarize_interactive_progress(db,pupil.id,item)
    assert report["practice_passed"] == 2 and report["questions"][0]["last_error_answer"] == "Bad" and report["questions"][0]["hints_used"] == 1
    assert not report["official"] and report["stages_completed"] == 0 and "Printer" in report["stages"][0]["last_error_answer"]
    saved["answers"]["one"] = 1; saved["checkedAnswers"]["one"] = 1; saved["attempts"]["one"] = 2; saved["answers"]["match"] = [0,1]; saved["checkedAnswers"]["match"] = [0,1]; saved["attempts"]["match"] = 1
    saved["answers"]["exam"] = 0; saved["studio"] = studio(); saved["studioAttempts"]["0"] = 2; saved["projectDraft"] = "Corrected explanation"
    second = write(client,item,result,saved); assert second.status_code == 200, second.text
    r2 = second.json(); assert r2["generation"] == 2 and r2["state"]["passed"]["one"] and r2["state"]["studio"]["stage"] == 4 and r2["state"]["examScore"] == 1
    report = summarize_interactive_progress(db,pupil.id,item)
    assert report["practice_passed"] == 3 and report["project_passed"] == 1 and report["stages_completed"] == 4
    assert report["questions"][0]["last_checked_answer"] == "Good" and report["questions"][0]["last_error_answer"] == "Bad"
    assert report["explanation"] == "Corrected explanation" and report["rubric_selected"] == ["Explain"]
    assert db.query(InteractiveProgress).count() == 1 and db.query(QuizAttempt).count() == 0 and db.query(ItemCompletion).count() == 0 and db.query(Progress).count() == 0
    readback = client.get(route(item)).json(); assert readback["generation"] == 2 and readback["state"] == r2["state"]


def test_stale_writes_conflict_and_accounts_isolate(client, db_session):
    db = db_session; c,v,i = add_course(db)
    a = make_user(db,"student","student-a"); b = make_user(db,"student","student-b"); enroll(db,a,c,v); enroll(db,b,c,v)
    as_user(client,a); initial = client.get(route(i)).json()
    first = write(client,i,initial,{"projectDraft":"A"}); assert first.status_code == 200
    # A second device read generation zero earlier; it cannot overwrite A.
    assert write(client,i,initial,{"projectDraft":"stale first"}).status_code == 409
    current = first.json(); second = write(client,i,current,{"projectDraft":"A newer"}); assert second.status_code == 200
    assert write(client,i,current,{"projectDraft":"stale update"}).status_code == 409
    as_user(client,b); rb = client.get(route(i)).json(); assert rb["state"] is None and rb["generation"] == 0
    # Cookie changed mid-flight; asserted learner must not be used to address A.
    assert write(client,i,initial,{"projectDraft":"leak"}).status_code == 409
    assert write(client,i,rb,{"projectDraft":"B"}).status_code == 200
    as_user(client,a); assert client.get(route(i)).json()["state"]["projectDraft"] == "A newer"
    assert db.query(InteractiveProgress).count() == 2


def test_changed_publication_is_separate_and_exact_clone_inherits_readonly(client, db_session):
    db=db_session; c,v,i=add_course(db); pupil=make_user(db,"student"); enrollment=enroll(db,pupil,c,v); as_user(client,pupil)
    r=client.get(route(i)).json(); assert write(client,i,r,{"projectDraft":"Historical"}).status_code == 200
    v2,i2=add_version(db,c,2,source=i,content=i.content); enrollment.course_version_id=v2.id;db.commit()
    assert client.get(route(i)).status_code==404
    inherited=client.get(route(i2)).json(); assert inherited["generation"]==0 and inherited["state"]["projectDraft"]=="Historical"
    assert db.query(InteractiveProgress).count()==1
    assert summarize_interactive_progress(db,pupil.id,i2)["explanation"]=="Historical"
    assert write(client,i2,inherited,{"projectDraft":"New version"}).status_code==200
    assert db.query(InteractiveProgress).count()==2
    changed=lesson();changed["title"]="Changed";v3,i3=add_version(db,c,3,source=i2,content=body(changed));enrollment.course_version_id=v3.id;db.commit()
    new=client.get(route(i3)).json();assert new["generation"]==0 and new["state"] is None and new["revision"]!=inherited["revision"]
    assert write(client,i3,inherited,{}).status_code==409
    assert db.query(InteractiveProgress).filter_by(item_id=i.id).one().state["projectDraft"]=="Historical"
    # Reverted authored content after a changed revision must not silently resurrect old work.
    v4,i4=add_version(db,c,4,source=i3,content=i.content);enrollment.course_version_id=v4.id;db.commit()
    assert client.get(route(i4)).json()["state"] is None


def test_enrollment_visibility_role_and_native_quiz_gate(client, db_session):
    db=db_session;c,v,i=add_course(db); student=make_user(db,"student"); other=make_user(db,"student","other"); methodist=make_user(db,"methodist");e=enroll(db,student,c,v)
    quiz=LearningItem(course_version_id=v.id,type=LearningItemType.QUIZ,title="Quiz",quiz_questions=[{"text":"Q","options":[{"text":"A","correct":True},{"text":"B","correct":False}]}]);db.add(quiz);db.commit()
    quiz_route=f"/api/courses/quizzes/{quiz.id}/attempts"
    c2,v2,i2=add_course(db);draft,di=add_version(db,c,2,published=False,source=i)
    draft_quiz=LearningItem(course_version_id=draft.id,type=LearningItemType.QUIZ,title="Draft quiz",quiz_questions=quiz.quiz_questions);db.add(draft_quiz);db.commit()
    as_user(client,methodist); assert client.get(route(i)).status_code==403;assert client.post(quiz_route,json={"answers":[[0]]}).status_code==403
    as_user(client,other); assert client.get(route(i)).status_code==404;assert client.post(quiz_route,json={"answers":[[0]]}).status_code==404
    as_user(client,student); assert client.get(route(i2)).status_code==404;assert client.get(route(di)).status_code==404;assert client.post(f"/api/courses/quizzes/{draft_quiz.id}/attempts",json={"answers":[[0]]}).status_code==404
    r=client.get(route(i)).json()
    i.unlock_rules={"after_item_id":quiz.id};db.commit();assert client.get(route(i)).status_code==404;assert write(client,i,r,{}).status_code==404
    assert client.post(quiz_route,json={"answers":[[0]]}).status_code==200
    assert client.get(route(i)).status_code==200
    i.is_archived=True;db.commit();assert client.get(route(i)).status_code==404;assert write(client,i,r,{}).status_code==404
    i.is_archived=False;e.status=EnrollmentStatus.SUSPENDED;db.commit();assert client.get(route(i)).status_code==404;assert client.post(quiz_route,json={"answers":[[0]]}).status_code==404
    assert db.query(InteractiveProgress).count()==0 and db.query(QuizAttempt).count()==1


def test_strict_and_bounded_state_and_stage_forgery(client, db_session):
    db=db_session;c,v,i=add_course(db);student=make_user(db,"student");enroll(db,student,c,v);as_user(client,student)
    r=client.get(route(i)).json()
    invalid=[{"user_id":999},{"answers":{"evil":1}},{"answers":{"one":True}},{"answers":{"multi":[0,0]}},{"answers":{"match":[2,1]}},{"answers":{"digits":"x"*41}},{"hints":{"one":3}},{"attempts":{"one":100001}},{"rubric":[1]},{"examFinished":True},{"mistakes":{"one":1},"attempts":{"one":1}},{"studio":studio(selected=["unknown"])},{"studioMistakes":{"4":studio()}},{"projectDraft":"a"*10001}]
    for plan in invalid:
        result=write(client,i,r,plan); assert result.status_code==422,(plan,result.text)
    assert client.put(route(i),content=b" "*200001,headers={"Content-Type":"application/json"}).status_code==413
    assert db.query(InteractiveProgress).count()==0
    result=write(client,i,r,{"studio":studio(partial=False),"passed":{"one":True},"answers":{"one":0}})
    assert result.status_code==200,result.text
    assert result.json()["state"]["studio"]["stage"]==3 and not result.json()["state"]["passed"]["one"]


def test_real_vpr_definitions_if_supplied():
    for key in ("VPR_LESSON", "VPR_MANUAL_LESSON"):
        path=os.environ.get(key)
        if path:
            checked=parse_definition(Path(path).read_text(encoding="utf-8")); assert checked["title"]
