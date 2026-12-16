from app.models import (
    Course,
    Enrollment,
    EnrollmentStatus,
    ItemCompletion,
    LearningItem,
    LearningItemType,
    OgeAttempt,
    EgeAttempt,
    ProjectSubmission,
    QuizAttempt,
    Submission,
    User,
    Verdict,
)
from sqlalchemy.orm import Session
from app.services.progress_calc import is_item_passed


def compute_progress_for_lms(db: Session, user: User) -> dict:
    """Собирает данные для CodelabStudentProgress на стороне портала
    (backend/app/schemas/codelab.py в learning-portal-main)."""
    submissions = (
        db.query(Submission)
        .filter(Submission.user_id == user.id)
        .order_by(Submission.created_at.desc())
        .all()
    )
    enrollments = db.query(Enrollment).filter(Enrollment.user_id == user.id).all()
    if not submissions and not enrollments:
        return None

    accepted_by_problem: dict[int, Submission] = {}
    for s in submissions:
        if s.verdict == Verdict.ACCEPTED and s.problem_revision_id not in accepted_by_problem:
            accepted_by_problem[s.problem_revision_id] = s

    points_total = int(sum((s.score or 0) for s in accepted_by_problem.values()))

    courses = []
    checklist_total = 0
    checklist_done = 0
    for enrollment in enrollments:
        course = db.get(Course, enrollment.course_id)
        if not course:
            continue
        version_id = enrollment.course_version_id
        if enrollment.status == EnrollmentStatus.ACTIVE:
            version_id = course.active_version_id or version_id
        if not version_id:
            continue
        task_items = (
            db.query(LearningItem)
            .filter(
                LearningItem.course_version_id == version_id,
                LearningItem.is_archived.is_(False),
                LearningItem.type.in_((LearningItemType.TASK, LearningItemType.OGE_TASK, LearningItemType.EGE_TASK)),
            )
            .all()
        )
        interactive_items = (
            db.query(LearningItem)
            .filter(
                LearningItem.course_version_id == version_id,
                LearningItem.is_archived.is_(False),
                LearningItem.type.in_((LearningItemType.SNAP_TASK, LearningItemType.GDEVELOP_TASK, LearningItemType.TURTLE_TASK)),
            )
            .all()
        )
        if not task_items and not interactive_items:
            continue
        course_checklist_total = sum(len(item.steps or []) for item in interactive_items)
        completion_rows = db.query(ItemCompletion).filter(
            ItemCompletion.user_id == user.id,
            ItemCompletion.item_id.in_([item.id for item in interactive_items]),
        ).all() if interactive_items else []
        course_checklist_done = sum(
            sum(1 for checked in (row.step_checks or []) if checked)
            for row in completion_rows
        )
        checklist_total += course_checklist_total
        checklist_done += course_checklist_done
        item_details = []
        course_items = (
            db.query(LearningItem)
            .filter(LearningItem.course_version_id == version_id, LearningItem.is_archived.is_(False))
            .order_by(LearningItem.position.asc(), LearningItem.id.asc())
            .all()
        )
        items_by_id = {item.id: item for item in course_items}
        for item in course_items:
            if item.type in (LearningItemType.MODULE, LearningItemType.SUBMODULE, LearningItemType.TOPIC, LearningItemType.SUBTOPIC):
                continue
            attempts = 0
            last_verdict = None
            last_score = None
            if item.type == LearningItemType.TASK and item.problem_revision_id:
                task_submissions = db.query(Submission).filter(
                    Submission.user_id == user.id,
                    Submission.problem_revision_id == item.problem_revision_id,
                ).order_by(Submission.created_at.desc()).all()
                attempts = len(task_submissions)
                if task_submissions:
                    last_verdict = task_submissions[0].verdict.value if task_submissions[0].verdict else None
                    last_score = task_submissions[0].score
            elif item.type == LearningItemType.QUIZ:
                quiz_attempts = db.query(QuizAttempt).filter(
                    QuizAttempt.user_id == user.id, QuizAttempt.item_id == item.id,
                ).order_by(QuizAttempt.created_at.desc()).all()
                attempts = len(quiz_attempts)
                if quiz_attempts:
                    last_score = quiz_attempts[0].score
            elif item.type == LearningItemType.PROJECT:
                project_attempts = db.query(ProjectSubmission).filter(
                    ProjectSubmission.user_id == user.id, ProjectSubmission.learning_item_id == item.id,
                ).order_by(ProjectSubmission.created_at.desc()).all()
                attempts = len(project_attempts)
                if project_attempts:
                    last_verdict = project_attempts[0].status.value
                    last_score = project_attempts[0].score
            elif item.type in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK):
                attempt_model = OgeAttempt if item.type == LearningItemType.OGE_TASK else EgeAttempt
                exam_attempts = db.query(attempt_model).filter(
                    attempt_model.user_id == user.id, attempt_model.item_id == item.id,
                ).order_by(attempt_model.created_at.desc()).all()
                attempts = len(exam_attempts)
                if exam_attempts:
                    last_verdict = "accepted" if exam_attempts[0].score >= 100 else "wrong_answer"
                    last_score = exam_attempts[0].score
            checks = []
            if item.steps:
                row = db.query(ItemCompletion).filter(
                    ItemCompletion.user_id == user.id, ItemCompletion.item_id == item.id,
                ).first()
                checks = [bool(value) for value in ((row.step_checks if row else []) or [])]
            if attempts or item.steps:
                item_details.append({
                    "item_id": item.id,
                    "title": item.title,
                    "type": item.type.value,
                    "completed": bool(is_item_passed(db, user.id, item)),
                    "attempts": attempts,
                    "step_checks": checks,
                    "step_total": len(item.steps or []),
                    "last_verdict": last_verdict,
                    "last_score": last_score,
                })
        problem_ids = {item.problem_revision_id for item in task_items if item.type == LearningItemType.TASK and item.problem_revision_id}
        oge_item_ids = {item.id for item in task_items if item.type in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK)}
        solved_problem_ids = problem_ids & accepted_by_problem.keys()
        solved_oge_item_ids = {
            item_id
            for item_id in oge_item_ids
            if is_item_passed(db, user.id, items_by_id[item_id])
        }
        courses.append({
            "course_id": course.id,
            "course_title": course.title,
            "tasks_total": len(problem_ids) + len(oge_item_ids),
            "tasks_solved": len(solved_problem_ids) + len(solved_oge_item_ids),
            "points": int(sum(accepted_by_problem[pid].score or 0 for pid in solved_problem_ids)),
            "checklist_steps_total": course_checklist_total,
            "checklist_steps_done": course_checklist_done,
            "items": item_details,
        })

    recent = [
        {
            "id": s.id,
            "task_title": s.problem_revision.title if s.problem_revision else f"Задача {s.problem_revision_id}",
            "verdict": s.verdict.value if s.verdict else None,
            "status": s.status.value,
            "created_at": s.created_at.isoformat(),
        }
        for s in submissions[:10]
    ]

    return {
        "points_total": points_total,
        "rank_name": None,
        "courses": courses,
        "recent_submissions": recent,
        "checklist_steps_total": checklist_total,
        "checklist_steps_done": checklist_done,
    }
