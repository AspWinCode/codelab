from collections import defaultdict

from sqlalchemy.orm import Session

from app.models import (
    Course, Enrollment, EnrollmentStatus, ItemCompletion, LearningItem,
    LearningItemType, OgeAttempt, EgeAttempt, ProjectSubmission, QuizAttempt,
    Submission, User, Verdict,
)
from app.services.progress_calc import passed_item_ids

STRUCTURAL = {LearningItemType.MODULE, LearningItemType.SUBMODULE,
              LearningItemType.TOPIC, LearningItemType.SUBTOPIC}
GRADED = {LearningItemType.TASK, LearningItemType.QUIZ, LearningItemType.OGE_TASK,
          LearningItemType.EGE_TASK, LearningItemType.PROJECT}
CODE_TASKS = {LearningItemType.TASK, LearningItemType.OGE_TASK, LearningItemType.EGE_TASK}
CHECKLISTS = {LearningItemType.SNAP_TASK, LearningItemType.GDEVELOP_TASK, LearningItemType.TURTLE_TASK}
INTERACTIVE_MARKER = '<!-- codelab-interactive:v1 -->'
QUIZ_ATTEMPT_DETAIL_LIMIT = 20


def _rows_by(rows, key):
    groups = defaultdict(list)
    for row in rows:
        groups[getattr(row, key)].append(row)
    return groups


def _quiz_question_detail(question, answer):
    # Use the same scoring rule as the ordinary native quiz. In particular,
    # answering with a subset or an extra option must not look correct.
    from app.services.course_admin import _score_quiz_attempt

    if question.get('kind') == 'short_text':
        selected = [str(answer)] if answer is not None and str(answer).strip() else []
        correct = [str(a) for a in question.get('accepted_answers') or []]
        actual = answer if answer is not None else ''
    else:
        options = question.get('options') or []
        valid = isinstance(answer, list) and all(type(i) is int and 0 <= i < len(options) for i in answer)
        indexes = sorted(set(answer)) if valid else []
        selected = [str(options[i].get('text', '')) for i in indexes]
        correct = [str(o.get('text', '')) for o in options if o.get('correct')]
        actual = indexes
        if not valid:
            return {'title': str(question.get('text', '')), 'selected': selected, 'correct': correct, 'is_correct': False}
    return {'title': str(question.get('text', '')), 'selected': selected, 'correct': correct,
            'is_correct': _score_quiz_attempt([question], [actual]) == 100}


def _quiz_attempt_detail(item, attempt):
    answers = attempt.answers if isinstance(attempt.answers, list) else []
    return {'id': attempt.id, 'created_at': attempt.created_at.isoformat(), 'score': attempt.score,
            'questions': [_quiz_question_detail(q, answers[i] if i < len(answers) else None)
                          for i, q in enumerate(item.quiz_questions or []) if isinstance(q, dict)]}


def _nearest_topic(item, by_id):
    parent = by_id.get(item.parent_id)
    seen = set()
    fallback = None
    while parent is not None and parent.id not in seen:
        if parent.type == LearningItemType.TOPIC:
            return parent
        if parent.type == LearningItemType.SUBTOPIC and fallback is None:
            fallback = parent
        seen.add(parent.id)
        parent = by_id.get(parent.parent_id)
    return fallback


def compute_progress_for_lms(db: Session, user: User, *, detail: bool = False, legacy: bool = False) -> dict | None:
    """Return existing legacy fields plus separate material/assessment progress.

    Personal answer histories and non-official practice details are opt-in for
    authenticated LMS staff only. The default response deliberately never sends
    answer texts or a student's written explanation to older LMS clients.
    """
    submissions = db.query(Submission).filter(Submission.user_id == user.id).order_by(
        Submission.created_at.desc(), Submission.id.desc()).all()
    enrollments = db.query(Enrollment).filter(Enrollment.user_id == user.id).all()
    if not submissions and not enrollments:
        return None

    accepted_by_problem = {}
    for submission in submissions:
        if submission.verdict == Verdict.ACCEPTED and submission.problem_revision_id not in accepted_by_problem:
            accepted_by_problem[submission.problem_revision_id] = submission
    coded_attempts = _rows_by(submissions, 'problem_revision_id')
    points_total = int(sum((s.score or 0) for s in accepted_by_problem.values()))
    courses, checklist_total, checklist_done = [], 0, 0
    problem_courses = defaultdict(set)

    for enrollment in enrollments:
        course = db.get(Course, enrollment.course_id)
        if not course:
            continue
        version_id = enrollment.course_version_id
        if enrollment.status == EnrollmentStatus.ACTIVE:
            version_id = course.active_version_id or version_id
        if not version_id:
            continue
        course_items = db.query(LearningItem).filter(
            LearningItem.course_version_id == version_id, LearningItem.is_archived.is_(False)
        ).order_by(LearningItem.position.asc(), LearningItem.id.asc()).all()
        by_id = {i.id: i for i in course_items}
        leaves = [i for i in course_items if i.type not in STRUCTURAL]
        if legacy and not any(i.type in CODE_TASKS | CHECKLISTS for i in leaves):
            continue  # preserve pre-v2 LMS visibility during rolling deployment
        ids = [i.id for i in leaves]
        completion_rows = db.query(ItemCompletion).filter(
            ItemCompletion.user_id == user.id, ItemCompletion.item_id.in_(ids)
        ).all() if ids else []
        completion_by_id = {r.item_id: r for r in completion_rows}
        graded_passed = passed_item_ids(db, user.id, leaves)

        def load_attempts(model, kind, item_key='item_id', order='created_at'):
            kind_ids = [i.id for i in leaves if i.type == kind]
            if not kind_ids:
                return {}
            rows = db.query(model).filter(model.user_id == user.id,
                getattr(model, item_key).in_(kind_ids)).order_by(
                getattr(model, order).desc(), model.id.desc()).all()
            return _rows_by(rows, item_key)

        native_attempts = load_attempts(QuizAttempt, LearningItemType.QUIZ)
        oge_attempts = load_attempts(OgeAttempt, LearningItemType.OGE_TASK)
        ege_attempts = load_attempts(EgeAttempt, LearningItemType.EGE_TASK)
        project_attempts = load_attempts(ProjectSubmission, LearningItemType.PROJECT,
                                         'learning_item_id', 'attempt_number')
        item_details, completed_ids, topic_leaves = [], set(), defaultdict(list)
        required_ids, graded_ids, theory_ids, quiz_ids = set(), set(), set(), set()
        course_checklist_total = course_checklist_done = 0
        for item in leaves:
            attempts, last_verdict, last_score, best_score = 0, None, None, None
            quiz_details, quiz_details_truncated = [], False
            completion = completion_by_id.get(item.id)
            checks = []
            if item.steps:
                saved = completion.step_checks if completion and isinstance(completion.step_checks, list) else []
                checks = [bool(saved[i]) if i < len(saved) else False for i in range(len(item.steps))]
            if item.type in CHECKLISTS:
                course_checklist_total += len(checks)
                course_checklist_done += (sum(bool(v) for v in (completion.step_checks or []))
                                          if legacy and completion else sum(checks))
            # Completion of a theory item is acknowledgement by the learner;
            # it deliberately is not evidence that every interactive task was solved.
            if item.type in GRADED:
                completed = item.id in graded_passed
            elif item.steps:
                completed = bool(checks) and all(checks)
            else:
                completed = completion is not None
            if completed:
                completed_ids.add(item.id)
            if item.is_required:
                required_ids.add(item.id)
                if item.type in GRADED and (item.type != LearningItemType.TASK or item.problem_revision_id):
                    graded_ids.add(item.id)
                topic = _nearest_topic(item, by_id)
                if topic:
                    topic_leaves[topic.id].append(item.id)
            if item.type == LearningItemType.THEORY:
                theory_ids.add(item.id)
            if item.type == LearningItemType.QUIZ:
                quiz_ids.add(item.id)
            if item.type == LearningItemType.TASK and item.problem_revision_id:
                rows = coded_attempts.get(item.problem_revision_id, [])
                attempts = len(rows)
                if rows:
                    last_verdict = rows[0].verdict.value if rows[0].verdict else None
                    last_score = rows[0].score
            elif item.type == LearningItemType.QUIZ:
                rows = native_attempts.get(item.id, [])
                attempts = len(rows)
                if rows:
                    last_score = rows[0].score
                    best_score = max(r.score for r in rows)
                    if detail:
                        quiz_details = [_quiz_attempt_detail(item, r) for r in rows[:QUIZ_ATTEMPT_DETAIL_LIMIT]]
                        quiz_details_truncated = attempts > QUIZ_ATTEMPT_DETAIL_LIMIT
            elif item.type == LearningItemType.PROJECT:
                rows = project_attempts.get(item.id, [])
                attempts = len(rows)
                if rows:
                    last_verdict = rows[0].status.value
                    last_score = rows[0].score
            elif item.type in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK):
                rows = (oge_attempts if item.type == LearningItemType.OGE_TASK else ege_attempts).get(item.id, [])
                attempts = len(rows)
                if rows:
                    last_verdict = 'accepted' if rows[0].score >= 100 else 'wrong_answer'
                    last_score = rows[0].score
            topic = _nearest_topic(item, by_id)
            is_interactive = bool(item.type == LearningItemType.THEORY and
                                  (item.content or '').startswith(INTERACTIVE_MARKER))
            # Keep summary responses small for older clients. Detailed trainer
            # view receives even not-started items, so a missing row isn't
            # mistaken for an unanswered task or a finished lesson.
            if legacy:
                if attempts or item.steps:
                    item_details.append({'item_id': item.id, 'title': item.title, 'type': item.type.value,
                        'completed': item.id in graded_passed, 'attempts': attempts,
                        'step_checks': [bool(v) for v in (completion.step_checks or [])] if item.steps and completion else [],
                        'step_total': len(item.steps or []), 'last_verdict': last_verdict, 'last_score': last_score})
                continue
            if detail or attempts or item.steps or completed or item.type in (LearningItemType.QUIZ, LearningItemType.THEORY):
                item_data = {'item_id': item.id, 'title': item.title, 'type': item.type.value,
                    'required': bool(item.is_required), 'completed': completed,
                    'completed_at': completion.completed_at.isoformat() if completion and completed and completion.completed_at else None,
                    'parent_title': topic.title if topic else None,
                    'attempts': attempts, 'step_checks': checks, 'step_total': len(item.steps or []),
                    'last_verdict': last_verdict, 'last_score': last_score, 'best_score': best_score,
                    'is_interactive_lecture': is_interactive}
                if detail:
                    item_data.update(quiz_attempts=quiz_details, quiz_attempts_truncated=quiz_details_truncated)
                    if is_interactive:
                        from app.services.interactive_progress import summarize_interactive_progress
                        item_data['interactive_practice'] = summarize_interactive_progress(db, user.id, item)
                item_details.append(item_data)

        checklist_total += course_checklist_total
        checklist_done += course_checklist_done
        task_items = [i for i in leaves if i.type in CODE_TASKS]
        problem_ids = {i.problem_revision_id for i in task_items if i.type == LearningItemType.TASK and i.problem_revision_id}
        exam_item_ids = {i.id for i in task_items if i.type in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK)}
        solved_problem_ids = problem_ids & accepted_by_problem.keys()
        for pid in problem_ids:
            problem_courses[pid].add(course.id)
        legacy_course = {
            'course_id': course.id, 'course_title': course.title,
            'tasks_total': len(problem_ids) + len(exam_item_ids),
            'tasks_solved': len(solved_problem_ids) + len(exam_item_ids & graded_passed),
            'points': int(sum(accepted_by_problem[pid].score or 0 for pid in solved_problem_ids)),
            'checklist_steps_total': course_checklist_total, 'checklist_steps_done': course_checklist_done,
            'items': item_details,
        }
        if legacy:
            courses.append(legacy_course)
            continue
        courses.append({**legacy_course,
            'course_version_id': version_id,
            'required_items_total': len(required_ids), 'required_items_completed': len(required_ids & completed_ids),
            'graded_items_total': len(graded_ids), 'graded_items_completed': len(graded_ids & completed_ids),
            'theory_total': len(theory_ids), 'theory_completed': len(theory_ids & completed_ids),
            'native_quiz_total': len(quiz_ids), 'native_quiz_attempted': sum(bool(native_attempts.get(i)) for i in quiz_ids),
            'topics_total': len(topic_leaves), 'topics_completed': sum(all(i in completed_ids for i in bucket) for bucket in topic_leaves.values()),
            'items': item_details,
        })

    recent = [{'id': s.id, 'task_title': s.problem_revision.title if s.problem_revision else f'Задача {s.problem_revision_id}',
               'verdict': s.verdict.value if s.verdict else None, 'status': s.status.value,
               'created_at': s.created_at.isoformat()} for s in submissions[:10]]
    if not legacy:
        for row, submission in zip(recent, submissions):
            linked = problem_courses.get(submission.problem_revision_id, set())
            if len(linked) == 1:
                row['course_id'] = next(iter(linked))
    return {'points_total': points_total, 'rank_name': None, 'courses': courses, 'recent_submissions': recent,
            'checklist_steps_total': checklist_total, 'checklist_steps_done': checklist_done}
