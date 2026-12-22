import hashlib
import hmac
from datetime import datetime, timezone

from app.config import settings
from app.models import (Course, CourseStatus, CourseVersion, Enrollment, EnrollmentStatus,
                        LearningItem, LearningItemType, QuizAttempt, ItemCompletion, Progress)
from app.services.progress import compute_progress_for_lms
from tests.conftest import as_user, make_user


def _fixture(db, student):
    course = Course(title='VPR fixture', status=CourseStatus.PUBLISHED)
    db.add(course); db.flush()
    v = CourseVersion(course_id=course.id, version_number=1, published_at=datetime.now(timezone.utc))
    db.add(v); db.flush(); course.active_version_id = v.id
    def item(kind, title, *, parent=None, **kw):
        x = LearningItem(course_version_id=v.id, type=kind, title=title, parent_id=parent, **kw)
        db.add(x); db.flush(); return x
    topic = item(LearningItemType.TOPIC, 'Devices')
    empty_topic = item(LearningItemType.TOPIC, 'Next topic')
    lecture = item(LearningItemType.THEORY, 'Reading', parent=topic.id, position=0, content='<p>Hello</p>')
    quiz = item(LearningItemType.QUIZ, 'Test', parent=topic.id, position=1, quiz_questions=[
        {'kind':'choice','text':'Input','options':[{'text':'Mouse','correct':True},{'text':'Monitor','correct':False},{'text':'Scanner','correct':True}]},
        {'kind':'short_text','text':'Storage','accepted_answers':['SSD'],'case_sensitive':False,'ignore_spaces':True},
    ])
    archived = item(LearningItemType.QUIZ, 'Archive', parent=topic.id, position=2, is_archived=True,
                    quiz_questions=[{'text':'hidden','options':[{'text':'x','correct':True}]}])
    optional = item(LearningItemType.THEORY, 'Optional', parent=topic.id, position=3, is_required=False)
    db.add(Enrollment(course_id=course.id, course_version_id=v.id, user_id=student.id, status=EnrollmentStatus.ACTIVE)); db.commit()
    return course, v, lecture, quiz, archived, optional


def _sig(ref):
    return hmac.new(settings.sso_kodex_shared_secret.encode(), ref.encode(), hashlib.sha256).hexdigest()


def test_quiz_only_course_included_even_without_attempts_and_topic_progress(client, db_session):
    s = make_user(db_session, 'student')
    course, v, lecture, quiz, archived, optional = _fixture(db_session, s)
    report = compute_progress_for_lms(db_session, s, detail=True)['courses'][0]
    assert report['course_id'] == course.id
    assert report['tasks_total'] == report['tasks_solved'] == 0
    assert (report['required_items_total'], report['required_items_completed']) == (2, 0)
    assert (report['graded_items_total'], report['graded_items_completed']) == (1, 0)
    assert (report['theory_total'], report['theory_completed']) == (2, 0)
    assert (report['topics_total'], report['topics_completed']) == (1, 0)
    assert (report['native_quiz_total'], report['native_quiz_attempted']) == (1, 0)
    assert {i['item_id'] for i in report['items']} == {lecture.id,quiz.id,optional.id}
    # The actual learner entry points (not direct DB writes).
    as_user(client, s)
    assert client.put(f'/api/courses/{course.id}/items/{lecture.id}/complete').status_code == 200
    route=f'/api/courses/quizzes/{quiz.id}/attempts'
    wrong=client.post(route,json={'answers':[[0], ' s s d ']}); assert wrong.status_code == 200 and wrong.json()['score']==50
    right=client.post(route,json={'answers':[[0,2],'SSD']}); assert right.status_code == 200 and right.json()['score']==100
    report=compute_progress_for_lms(db_session,s,detail=True)['courses'][0]
    assert (report['required_items_completed'],report['graded_items_completed'],report['theory_completed'],report['topics_completed']) == (2,1,1,1)
    assert report['native_quiz_attempted']==1
    byid={i['item_id']:i for i in report['items']}
    assert byid[lecture.id]['completed_at'] and byid[lecture.id]['completed']
    q=byid[quiz.id]; assert q['attempts']==2 and q['last_score']==q['best_score']==100 and q['completed']
    wrong_detail=q['quiz_attempts'][1]['questions']
    assert wrong_detail[0]=={'title':'Input','selected':['Mouse'],'correct':['Mouse','Scanner'],'is_correct':False}
    assert wrong_detail[1]['is_correct'] is True
    assert db_session.query(Progress).filter_by(user_id=s.id).one().total_items==1
    assert db_session.query(ItemCompletion).filter_by(user_id=s.id).count()==1


def test_signed_detail_scope_and_student_history_isolation(client,db_session,monkeypatch):
    s=make_user(db_session,'student'); other=make_user(db_session,'student','lp-other-student')
    course,v,lecture,quiz,*_=_fixture(db_session,s)
    db_session.add(Enrollment(course_id=course.id,course_version_id=v.id,user_id=other.id,status=EnrollmentStatus.ACTIVE))
    db_session.add_all([QuizAttempt(user_id=s.id,item_id=quiz.id,answers=[[0,2],'SSD'],score=100),
                        QuizAttempt(user_id=other.id,item_id=quiz.id,answers=[[1],'other'],score=0)])
    db_session.commit()
    monkeypatch.setattr(settings,'sso_kodex_shared_secret','fixture-only-signature')
    route=f'/api/internal/lms-progress/{s.external_ref}'
    summary=client.get(route,headers={'X-LP-Signature':_sig(s.external_ref)})
    assert summary.status_code==200, summary.text
    assert summary.json()['courses']==[]  # legacy visibility unchanged before LMS rollout
    assert client.get(route+'?summary_v2=true',headers={'X-LP-Signature':_sig(s.external_ref)}).status_code==401
    v2=client.get(route+'?summary_v2=true',headers={'X-LP-Signature':_sig(s.external_ref+':training-summary')})
    assert v2.status_code==200
    summary_items=v2.json()['courses'][0]['items']; assert all('quiz_attempts' not in i and 'interactive_practice' not in i for i in summary_items)
    assert client.get(route+'?detail=true',headers={'X-LP-Signature':_sig(s.external_ref+':training-summary')}).status_code==401
    assert client.get(route+'?summary_v2=true&detail=true',headers={'X-LP-Signature':_sig(s.external_ref+':training-detail')}).status_code==422
    refused=client.get(route+'?detail=true',headers={'X-LP-Signature':_sig(s.external_ref)})
    assert refused.status_code==401
    detail=client.get(route+'?detail=true',headers={'X-LP-Signature':_sig(s.external_ref+':training-detail')})
    assert detail.status_code==200,detail.text
    q=next(i for i in detail.json()['courses'][0]['items'] if i['item_id']==quiz.id)
    assert q['attempts']==1 and q['quiz_attempts'][0]['score']==100
    assert q['quiz_attempts'][0]['questions'][1]['selected']==['SSD']
    assert 'other' not in detail.text


def test_latest_best_and_history_bound_are_independent(db_session):
    s=make_user(db_session,'student'); _,_,_,quiz,*_=_fixture(db_session,s)
    for i in range(22):
        db_session.add(QuizAttempt(user_id=s.id,item_id=quiz.id,answers=[[0,2],'SSD'] if i==0 else [[1],'bad'],score=100 if i==0 else 0))
    db_session.commit()
    report=compute_progress_for_lms(db_session,s,detail=True)['courses'][0]
    q=next(i for i in report['items'] if i['item_id']==quiz.id)
    assert (q['attempts'],q['last_score'],q['best_score'])==(22,0,100)
    assert q['completed'] and len(q['quiz_attempts'])==20 and q['quiz_attempts_truncated']


def test_learner_interactive_report_is_separate_from_official_grades(client, db_session, monkeypatch):
    from tests.test_interactive_progress import add_course, enroll, route, write, studio
    from app.models import InteractiveProgress
    pupil=make_user(db_session,'student'); course,version,item=add_course(db_session)
    enroll(db_session,pupil,course,version);as_user(client,pupil)
    before=client.get(route(item)).json(); assert before['state'] is None
    wrong={'answers':{'one':0},'attempts':{'one':1},'checkedAnswers':{'one':0},'hints':{'one':1},
           'studio':studio(stage=0,selected=['printer']), 'studioAttempts':{'0':1},
           'studioMistakes':{'0':studio(stage=0,selected=['printer'])}, 'projectDraft':'First thought'}
    saved=write(client,item,before,wrong);assert saved.status_code==200,saved.text
    state=saved.json()['state'];state['answers']['one']=1;state['checkedAnswers']['one']=1;state['attempts']['one']=2
    state['studio']=studio();state['studioAttempts']['0']=2;state['projectDraft']='Corrected explanation'
    saved=write(client,item,saved.json(),state);assert saved.status_code==200,saved.text
    monkeypatch.setattr(settings,'sso_kodex_shared_secret','fixture-only-signature')
    endpoint=f'/api/internal/lms-progress/{pupil.external_ref}'
    detail=client.get(endpoint+'?detail=true',headers={'X-LP-Signature':_sig(pupil.external_ref+':training-detail')})
    assert detail.status_code==200,detail.text
    report=detail.json()['courses'][0];assert report['graded_items_total']==report['graded_items_completed']==0
    assert report['required_items_total']==1 and report['required_items_completed']==0
    detail_item=report['items'][0]; assert detail_item['is_interactive_lecture'] and not detail_item['completed']
    practice=detail_item['interactive_practice'];assert practice['official'] is False
    assert practice['stages_completed']==4 and practice['questions'][0]['is_correct'] is True
    assert practice['questions'][0]['last_error_answer']=='Bad' and practice['questions'][0]['hints_used']==1
    assert practice['explanation']=='Corrected explanation'
    summary=client.get(endpoint+'?summary_v2=true',headers={'X-LP-Signature':_sig(pupil.external_ref+':training-summary')}).json()
    assert 'interactive_practice' not in summary['courses'][0]['items'][0]
    assert db_session.query(InteractiveProgress).count()==1
    assert db_session.query(QuizAttempt).count()==db_session.query(ItemCompletion).count()==db_session.query(Progress).count()==0


def test_legacy_lms_summary_retains_original_checklist_and_quiz_shape(client, db_session, monkeypatch):
    s=make_user(db_session,'student');course,v,_,quiz,*_=_fixture(db_session,s)
    snap=LearningItem(course_version_id=v.id,type=LearningItemType.SNAP_TASK,title='Legacy Snap',steps=[{'title':'A'},{'title':'B'}]);db_session.add(snap);db_session.flush()
    db_session.add(ItemCompletion(user_id=s.id,item_id=snap.id,step_checks=[True,False]))
    db_session.add(QuizAttempt(user_id=s.id,item_id=quiz.id,answers=[[0,2],'SSD'],score=100));db_session.commit()
    monkeypatch.setattr(settings,'sso_kodex_shared_secret','fixture-only-signature')
    route=f'/api/internal/lms-progress/{s.external_ref}';report=client.get(route,headers={'X-LP-Signature':_sig(s.external_ref)}).json()
    assert set(report)=={'points_total','rank_name','courses','recent_submissions','checklist_steps_total','checklist_steps_done'}
    legacy=report['courses'][0];assert set(legacy)=={'course_id','course_title','tasks_total','tasks_solved','points','checklist_steps_total','checklist_steps_done','items'}
    assert report['checklist_steps_total']==2 and report['checklist_steps_done']==1
    byid={i['item_id']:i for i in legacy['items']};assert set(byid)=={snap.id,quiz.id}
    assert set(byid[quiz.id])=={'item_id','title','type','completed','attempts','step_checks','step_total','last_verdict','last_score'}
    assert byid[quiz.id]['last_score']==100 and byid[snap.id]['step_checks']==[True,False]
