"""Isolated API tests for exercise 02, never writes production."""
import copy
from pathlib import Path
import pytest
from app.models import Course, CourseStatus, InteractiveProgress, ItemCompletion, Progress, QuizAttempt
from app.services.interactive_progress import parse_definition, normalize_state, PracticeState, summarize_interactive_progress
from tests.conftest import as_user, make_user
from tests.test_interactive_progress import add_version, enroll, route, write, studio, body, lesson

CONTENT = (Path(__file__).resolve().parents[2] / "content" / "vpr7-02-prototype" / "lesson-02.clesson").read_text()
def state():
    return {"kind":"files-workshop-v1", "apps":{"sound":"audio","plan":"sheet","device":"os"}, "sort":{"notice":"text","poster":"image","intro":"audio","list":"sheet","backup":"archive","video":"video"}, "sortChecked":True, "prediction":"export", "firstPrediction":"rename","conversion":"exported", "opened":True, "exported":True,"outgoing":["notice","poster","schedule","rehearsal-mp3"], "packageChecked":True}


def test_definition_and_forged_flags():
    lesson = parse_definition(CONTENT)
    wrong = state(); wrong.update(apps={"sound":"text"}, sort={"intro":"image"}, conversion="renamed", outgoing=["notice","poster","backup"])
    result=normalize_state(lesson, PracticeState(studio=wrong))
    assert not result["studio"]["sortChecked"] and not result["studio"]["opened"] and not result["studio"]["packageChecked"]
    assert result["studio"]["apps"] == {"sound":"text"}


@pytest.mark.parametrize("patch",[
    {"apps":{"unknown":"audio"}},{"sort":{"intro":"unknown"}},{"outgoing":["notice","notice"]},{"outgoing":["rehearsal-mp3"],"exported":False},{"conversion":"exported","prediction":"","firstPrediction":""},{"conversion":"renamed","prediction":"rename","firstPrediction":""},
])
def test_bad_workshop_state_rejected(patch):
    s=state();s.update(patch)
    with pytest.raises(Exception) as exc: normalize_state(parse_definition(CONTENT), PracticeState(studio=s))
    assert exc.value.status_code == 422


def test_cross_type_state_rejected():
    with pytest.raises(Exception) as exc: normalize_state(parse_definition(CONTENT), PracticeState(studio=studio()))
    assert exc.value.status_code == 422
    with pytest.raises(Exception) as exc: normalize_state(parse_definition(body(lesson())), PracticeState(studio=state()))
    assert exc.value.status_code == 422


def test_new_workshop_api_trainer_report_and_isolation(client, db_session):
    db=db_session; c=Course(title="Workshop",status=CourseStatus.PUBLISHED); db.add(c);db.flush();v,i=add_version(db,c,1,content=CONTENT)
    a=make_user(db,"student","workshop-a");b=make_user(db,"student","workshop-b");enroll(db,a,c,v);enroll(db,b,c,v);as_user(client,a)
    initial=client.get(route(i)).json()
    wrong=state();wrong.update(apps={"sound":"text"},sort={"notice":"archive"},conversion="renamed",outgoing=["backup"],exported=False)
    first=write(client,i,initial,{"studio":wrong,"studioAttempts":{"0":1,"1":1,"2":1,"3":1},"studioMistakes":{str(k):wrong for k in range(4)},"projectDraft":"Первая попытка"})
    assert first.status_code==200,first.text
    report=summarize_interactive_progress(db,a.id,i);assert report["stages_completed"]==0 and report["stage_total"]==4
    for stage in report["stages"]: assert stage["attempts"]==1 and stage["last_error_answer"]
    assert "WAV (имя MP3)" in report["stages"][2]["last_error_answer"]
    prior=first.json();s=prior["state"];s["studio"]=state();s["studioAttempts"]={str(k):2 for k in range(4)};s["projectDraft"]="Экспорт меняет содержимое."
    second=write(client,i,prior,s);assert second.status_code==200,second.text
    assert client.get(route(i)).json()["state"]==second.json()["state"]
    report=summarize_interactive_progress(db,a.id,i);assert report["stages_completed"]==4
    assert report["stages"][2]["answer"].startswith("Первое предсказание: Переименование")
    assert report["stages"][3]["answer"].endswith("rehearsal.mp3")
    assert report["explanation"]=="Экспорт меняет содержимое." and report["official"] is False
    assert db.query(InteractiveProgress).count()==1 and db.query(ItemCompletion).count()==0 and db.query(QuizAttempt).count()==0 and db.query(Progress).count()==0
    as_user(client,b);assert client.get(route(i)).json()["state"] is None
    assert write(client,i,initial,{}).status_code==409

ENHANCED = (Path(__file__).resolve().parents[2] / "content" / "vpr7-02-prototype" / "lesson-02-practice.clesson").read_text(encoding="utf-8")


def enhanced_state():
    s = state()
    s["apps"]["poster"] = "image"
    s["actions"] = {"trim":3,"counts":[3,5,4],"totalChecked":True,"rotation":0,"imageSaved":True,"keyboard":True,"renameTested":True}
    return s


def test_enhanced_guard_and_report(client, db_session):
    from app.services.course_admin import mark_content_item_completed
    from fastapi import HTTPException
    db=db_session; c=Course(title="Enhanced workshop",status=CourseStatus.PUBLISHED); db.add(c);db.flush();v,i=add_version(db,c,1,content=ENHANCED)
    a=make_user(db,"student","workshop-enhanced");enroll(db,a,c,v);as_user(client,a)
    with pytest.raises(HTTPException) as ex: mark_content_item_completed(db,a.id,i)
    assert ex.value.status_code==422
    initial=client.get(route(i)).json()
    wrong=enhanced_state();wrong["actions"]["trim"]=1;wrong["actions"]["renameTested"]=False;wrong["actions"]["counts"]=[3,5,3];wrong["actions"]["rotation"]=1
    first=write(client,i,initial,{"studio":wrong,"projectDraft":"Мой ответ не подходит."})
    assert first.status_code==200,first.text
    report=summarize_interactive_progress(db,a.id,i)
    assert report["stages_completed"]==2
    assert not report["stages"][0]["completed"] and not report["stages"][2]["completed"]
    with pytest.raises(HTTPException): mark_content_item_completed(db,a.id,i)
    second=write(client,i,first.json(),{"studio":enhanced_state(),"projectDraft":""})
    assert second.status_code==200,second.text
    assert summarize_interactive_progress(db,a.id,i)["stages_completed"]==4
    with pytest.raises(HTTPException): mark_content_item_completed(db,a.id,i)
    third=write(client,i,second.json(),{"studio":enhanced_state(),"projectDraft":"Экспорт изменяет содержимое, а не только имя."})
    assert third.status_code==200,third.text
    mark_content_item_completed(db,a.id,i)
    assert db.query(ItemCompletion).filter_by(user_id=a.id,item_id=i.id).count()==1
    mark_content_item_completed(db,a.id,i)
    assert db.query(ItemCompletion).filter_by(user_id=a.id,item_id=i.id).count()==1
