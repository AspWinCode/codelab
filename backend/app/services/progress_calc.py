"""GRD-002, GRD-004, GRD-005: официальный результат задачи по политике
(лучший/последний/первая принятая попытка), пересчёт прогресса курса и
доступности зависимых элементов после каждой оценки.

GRD-003 (штраф за попытки/просрочку) не реализован — нет ни счётчика
"платных" попыток сверх бесплатных, ни хранения дедлайна на элементе,
см. README.
"""
from typing import Optional

from sqlalchemy.orm import Session

from app.models import (
    Course,
    Enrollment,
    EnrollmentStatus,
    CourseVersion,
    ItemCompletion,
    LearningItem,
    LearningItemType,
    NotificationType,
    ProblemRevision,
    ProjectSubmission,
    ProjectSubmissionStatus,
    Progress,
    QuizAttempt,
    OgeAttempt,
    EgeAttempt,
    Submission,
    SubmissionStatus,
    Verdict,
)
from app.services.notifications import notify


def _effective_score(submission: Submission) -> float:
    # GRD-004: ручная корректировка приоритетнее авто-результата, но исходный
    # результат (submission.score/verdict) никогда не перезаписывается.
    if submission.manual_score_override is not None:
        return submission.manual_score_override
    return submission.score or 0.0


def resolve_official_score(db: Session, user_id: int, problem_revision_id: int) -> Optional[float]:
    """GRD-002: официальный балл по задаче — лучший/последний/первая принятая
    попытка, в зависимости от scoring_policy задачи. None — попыток ещё не было."""
    problem = db.query(ProblemRevision).filter(ProblemRevision.id == problem_revision_id).first()
    if not problem:
        return None

    submissions = (
        db.query(Submission)
        .filter(
            Submission.user_id == user_id,
            Submission.problem_revision_id == problem_revision_id,
            Submission.status == SubmissionStatus.DONE,
        )
        .order_by(Submission.created_at.asc())
        .all()
    )
    if not submissions:
        return None

    if problem.scoring_policy == "last":
        return _effective_score(submissions[-1])
    if problem.scoring_policy == "first_accepted":
        for s in submissions:
            if s.verdict == Verdict.ACCEPTED:
                return _effective_score(s)
        return None
    # "best" — политика по умолчанию.
    return max(_effective_score(s) for s in submissions)


def _official_submission(db: Session, user_id: int, problem_revision_id: int) -> Optional[Submission]:
    problem = db.query(ProblemRevision).filter(ProblemRevision.id == problem_revision_id).first()
    if not problem:
        return None
    submissions = (
        db.query(Submission)
        .filter(
            Submission.user_id == user_id,
            Submission.problem_revision_id == problem_revision_id,
            Submission.status == SubmissionStatus.DONE,
        )
        .order_by(Submission.created_at.asc())
        .all()
    )
    if not submissions:
        return None
    if problem.scoring_policy == "last":
        return submissions[-1]
    if problem.scoring_policy == "first_accepted":
        return next((s for s in submissions if s.verdict == Verdict.ACCEPTED), None)
    return max(submissions, key=lambda s: (_effective_score(s), s.verdict == Verdict.ACCEPTED))


def resolve_official_quiz_score(db: Session, user_id: int, item_id: int) -> Optional[float]:
    """Аналог resolve_official_score для теста — лучший результат из всех
    попыток (единственная политика подсчёта, у теста нет scoring_policy как
    у задачи — не нужно, пока не попросили)."""
    best = (
        db.query(QuizAttempt.score)
        .filter(QuizAttempt.user_id == user_id, QuizAttempt.item_id == item_id)
        .order_by(QuizAttempt.score.desc())
        .first()
    )
    return best[0] if best else None


def resolve_official_oge_score(db: Session, user_id: int, item_id: int) -> Optional[float]:
    best = db.query(OgeAttempt.score).filter(
        OgeAttempt.user_id == user_id, OgeAttempt.item_id == item_id
    ).order_by(OgeAttempt.score.desc()).first()
    return best[0] if best else None


def resolve_official_ege_score(db: Session, user_id: int, item_id: int) -> Optional[float]:
    best = db.query(EgeAttempt.score).filter(
        EgeAttempt.user_id == user_id, EgeAttempt.item_id == item_id
    ).order_by(EgeAttempt.score.desc()).first()
    return best[0] if best else None


def _latest_project_submission(db: Session, user_id: int, item_id: int) -> Optional[ProjectSubmission]:
    """"На доработку" заводит новую попытку (attempt_number+1), старая
    остаётся в истории (см. app/services/project_admin.py) — для прогресса
    и индикатора "пройдено" важна только последняя."""
    return (
        db.query(ProjectSubmission)
        .filter(ProjectSubmission.user_id == user_id, ProjectSubmission.learning_item_id == item_id)
        .order_by(ProjectSubmission.attempt_number.desc())
        .first()
    )


def _resolve_official_item_score(db: Session, user_id: int, item: LearningItem) -> Optional[float]:
    if item.type == LearningItemType.TASK and item.problem_revision_id:
        return resolve_official_score(db, user_id, item.problem_revision_id)
    if item.type == LearningItemType.QUIZ:
        return resolve_official_quiz_score(db, user_id, item.id)
    if item.type == LearningItemType.OGE_TASK:
        return resolve_official_oge_score(db, user_id, item.id)
    if item.type == LearningItemType.EGE_TASK:
        return resolve_official_ege_score(db, user_id, item.id)
    if item.type == LearningItemType.PROJECT:
        submission = _latest_project_submission(db, user_id, item.id)
        if not submission or submission.status != ProjectSubmissionStatus.ACCEPTED:
            return None
        # Тренер не обязан проставлять числовую оценку, чтобы принять работу
        # (review_comment/score опциональны) — считаем её полным баллом, раз
        # статус "принято" уже и есть критерий прохождения для проекта.
        return submission.score if submission.score is not None else 100.0
    return None


def is_item_passed(db: Session, user_id: int, item: LearningItem) -> bool:
    """Задача/тест считаются пройденными только при ПОЛНОМ балле (100) —
    частично верное решение (Wrong Answer с частичным score > 0 за
    пройденные тесты) не должно засчитываться как решённое, открывать
    зависимый контент или попадать в "решено" на дашборде/в дереве курса.
    Проект считается пройденным по статусу "принято" тренером — числовая
    оценка на нём опциональна и не обязана достигать 100, поэтому не
    используем общий порог "score >= 100" ниже (см. _resolve_official_item_score)."""
    if item.type == LearningItemType.TASK and item.problem_revision_id:
        submission = _official_submission(db, user_id, item.problem_revision_id)
        if not submission or _effective_score(submission) < 100:
            return False
        # A full score from the judge must be Accepted. A teacher's explicit
        # manual grade may override the automatic verdict.
        return submission.verdict == Verdict.ACCEPTED or submission.manual_score_override is not None
    if item.type == LearningItemType.PROJECT:
        submission = _latest_project_submission(db, user_id, item.id)
        return bool(submission and submission.status == ProjectSubmissionStatus.ACCEPTED)
    score = _resolve_official_item_score(db, user_id, item)
    return score is not None and score >= 100


def is_item_unlocked(db: Session, user_id: int, item: LearningItem, items_by_id: dict[int, LearningItem]) -> bool:
    """LMS-004: условие открытия — сейчас поддерживается только
    {"after_item_id": <id>}. Без unlock_rules элемент открыт всегда."""
    after_id = (item.unlock_rules or {}).get("after_item_id")
    if not after_id:
        return True
    predecessor = items_by_id.get(after_id)
    if not predecessor:
        return False
    if db.query(ItemCompletion.id).filter_by(user_id=user_id, item_id=after_id).first():
        return True
    return is_item_passed(db, user_id, predecessor)


def passed_item_ids(db: Session, user_id: int, items: list[LearningItem]) -> set[int]:
    return _item_results(db, user_id, items)[0]


def _item_results(db: Session, user_id: int, items: list[LearningItem]) -> tuple[set[int], dict[int, float]]:
    """Load completion for a course in batches. Keep the same scoring rules as is_item_passed."""
    task_items = [i for i in items if i.type == LearningItemType.TASK and i.problem_revision_id]
    problem_ids = {i.problem_revision_id for i in task_items}
    passed_problems = set()
    problem_scores = {}
    if problem_ids:
        rows = (db.query(Submission.problem_revision_id, Submission.verdict, Submission.score,
                         Submission.manual_score_override, ProblemRevision.scoring_policy)
                .join(ProblemRevision, ProblemRevision.id == Submission.problem_revision_id)
                .filter(Submission.user_id == user_id, Submission.problem_revision_id.in_(problem_ids),
                        Submission.status == SubmissionStatus.DONE)
                .order_by(Submission.created_at.asc(), Submission.id.asc()).all())
        grouped = {}
        for row in rows:
            grouped.setdefault(row.problem_revision_id, []).append(row)
        for problem_id, attempts in grouped.items():
            def score(row):
                return row.manual_score_override if row.manual_score_override is not None else (row.score or 0.0)
            policy = attempts[0].scoring_policy
            if policy == "last":
                chosen = attempts[-1]
            elif policy == "first_accepted":
                chosen = next((a for a in attempts if a.verdict == Verdict.ACCEPTED), None)
            else:
                chosen = max(attempts, key=lambda a: (score(a), a.verdict == Verdict.ACCEPTED))
            if chosen:
                problem_scores[problem_id] = score(chosen)
            if chosen and score(chosen) >= 100 and (chosen.verdict == Verdict.ACCEPTED or chosen.manual_score_override is not None):
                passed_problems.add(problem_id)
    passed = {i.id for i in task_items if i.problem_revision_id in passed_problems}
    scores = {i.id: problem_scores[i.problem_revision_id] for i in task_items if i.problem_revision_id in problem_scores}
    for model, kind in ((QuizAttempt, LearningItemType.QUIZ), (OgeAttempt, LearningItemType.OGE_TASK),
                        (EgeAttempt, LearningItemType.EGE_TASK)):
        ids = {i.id for i in items if i.type == kind}
        if ids:
            from sqlalchemy import func
            best = (db.query(model.item_id, func.max(model.score))
                    .filter(model.user_id == user_id, model.item_id.in_(ids))
                    .group_by(model.item_id).all())
            scores.update(best)
            passed.update(item_id for item_id, score_value in best if score_value >= 100)
    project_ids = {i.id for i in items if i.type == LearningItemType.PROJECT}
    if project_ids:
        rows = (db.query(ProjectSubmission.learning_item_id, ProjectSubmission.status, ProjectSubmission.score)
                .filter(ProjectSubmission.user_id == user_id, ProjectSubmission.learning_item_id.in_(project_ids))
                .order_by(ProjectSubmission.attempt_number.desc(), ProjectSubmission.id.desc()).all())
        seen = set()
        for item_id, status, points in rows:
            if item_id not in seen and status == ProjectSubmissionStatus.ACCEPTED:
                passed.add(item_id)
                scores[item_id] = points if points is not None else 100.0
            seen.add(item_id)
    return passed, scores


def _matching_enrollments(db: Session, user_id: int, version_ids: set[int]):
    """Resolve legacy assignments against the same published version as the tree."""
    if not version_ids:
        return
    rows = (db.query(Enrollment, Course.active_version_id)
            .join(Course, Course.id == Enrollment.course_id)
            .filter(Enrollment.user_id == user_id,
                    Course.id.in_(db.query(CourseVersion.course_id).filter(CourseVersion.id.in_(version_ids))))
            .all())
    for enrollment, active_id in rows:
        if active_id and enrollment.status == EnrollmentStatus.ACTIVE:
            if active_id not in version_ids:
                continue
            enrollment.course_version_id = active_id
        if enrollment.course_version_id in version_ids:
            yield enrollment


def _update_item_progress(db: Session, user_id: int, item_id: int, *, remember=False) -> None:
    item = db.get(LearningItem, item_id)
    if not item:
        return
    for enrollment in _matching_enrollments(db, user_id, {item.course_version_id}):
        if remember:
            enrollment.last_item_id = item.id
        _recompute_course_progress(db, enrollment)


def recompute_progress_for_quiz_attempt(db: Session, attempt: QuizAttempt) -> None:
    _update_item_progress(db, attempt.user_id, attempt.item_id)


def recompute_progress_for_project(db: Session, submission: ProjectSubmission) -> None:
    _update_item_progress(db, submission.user_id, submission.learning_item_id)


def recompute_progress_for_submission(db: Session, submission: Submission) -> None:
    versions = db.query(LearningItem.course_version_id).filter_by(problem_revision_id=submission.problem_revision_id)
    for enrollment in _matching_enrollments(db, submission.user_id, {v for v, in versions}):
        _recompute_course_progress(db, enrollment)


def _recompute_course_progress(db: Session, enrollment: Enrollment, *, commit: bool = True) -> None:
    gradable_items = (
        db.query(LearningItem)
        .filter(
            LearningItem.course_version_id == enrollment.course_version_id,
            LearningItem.is_archived.is_(False),
            LearningItem.type.in_([
                LearningItemType.TASK,
                LearningItemType.QUIZ,
                LearningItemType.OGE_TASK,
                LearningItemType.EGE_TASK,
                LearningItemType.PROJECT,
            ]),
        )
        .all()
    )
    required_items = [
        i for i in gradable_items
        if i.is_required and (i.problem_revision_id if i.type == LearningItemType.TASK else True)
    ]

    total = len(required_items)
    passed, scores = _item_results(db, enrollment.user_id, required_items)
    completed = len(passed)
    points = sum(scores.get(item.id, 0) * item.weight for item in required_items)

    progress = (
        db.query(Progress)
        .filter(Progress.user_id == enrollment.user_id, Progress.course_id == enrollment.course_id)
        .first()
    )
    if not progress:
        progress = Progress(user_id=enrollment.user_id, course_id=enrollment.course_id)
        db.add(progress)

    progress.completed_items = completed
    progress.total_items = total
    progress.percent = round(100 * completed / total, 2) if total else 0.0
    progress.points = int(points)
    if commit:
        db.commit()


def recompute_progress_for_oge_attempt(db: Session, attempt: OgeAttempt) -> None:
    _update_item_progress(db, attempt.user_id, attempt.item_id, remember=True)


def recompute_progress_for_ege_attempt(db: Session, attempt: EgeAttempt) -> None:
    _update_item_progress(db, attempt.user_id, attempt.item_id, remember=True)


def apply_manual_grade(db: Session, submission_id: int, score: float, comment: str) -> Submission:
    """GRD-004: ручная корректировка результата — исходный авто-результат
    (submission.score/verdict) не трогаем, комментарий обязателен."""
    from fastapi import HTTPException

    if not comment.strip():
        raise HTTPException(status_code=422, detail="Комментарий обязателен при ручной корректировке")

    submission = db.query(Submission).filter(Submission.id == submission_id).first()
    if not submission:
        raise HTTPException(status_code=404, detail="Посылка не найдена")

    submission.manual_score_override = score
    submission.manual_comment = comment
    db.commit()
    db.refresh(submission)

    recompute_progress_for_submission(db, submission)  # GRD-005

    # NTF-001: результат ручной проверки + комментарий преподавателя — одно
    # уведомление, комментарий у нас всегда идёт вместе с оценкой.
    item = (
        db.query(LearningItem)
        .filter(LearningItem.problem_revision_id == submission.problem_revision_id)
        .first()
    )
    task_title = item.title if item else f"задача {submission.problem_revision_id}"
    notify(
        db, submission.user_id, NotificationType.MANUAL_REVIEW_RESULT,
        f"Проверена работа: {task_title}",
        body=f"Балл: {score}. {comment}",
    )

    return submission
