"""Общая логика конструктора курса (LMS-001..006, TASK-001..004), вызываемая
из двух мест:
- app/routers/courses.py — прямой вход методиста в браузер Codelab по SSO-cookie;
- app/routers/lms_admin.py — сервер-к-серверу от learning-portal-main (методист
  и преподаватель работают через свой аккаунт LMS, без входа в Codelab напрямую;
  это основной путь, см. README).
"""
from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy.orm import Session, defer

from app.models import (
    AuditEvent,
    Course,
    CourseStatus,
    CourseVersion,
    Draft,
    Enrollment,
    EnrollmentStatus,
    ItemCompletion, LearningItem,
    LearningItemType,
    ProblemRevision,
    ProjectSubmission,
    QuizAttempt,
    OgeAttempt,
    EgeAttempt,
    Submission,
    SubmissionStatus,
    User,
)
from app.schemas import (
    CourseArchiveIn,
    CourseCreate,
    CourseUpdate,
    LearningItemCreate,
    LearningItemOut,
    LearningItemTree,
    LearningItemUpdate,
    ProblemRevisionCreate,
    ProblemRevisionStudentOut,
    ProblemTestOut,
    SubmissionReviewOut,
)
from app.services.lms_client import notify_course_webhook
from app.services.oge_checker import check_oge_answer
from app.services.progress_calc import (
    passed_item_ids,
    _recompute_course_progress,
    is_item_passed,
    is_item_unlocked,
    recompute_progress_for_quiz_attempt,
    recompute_progress_for_oge_attempt,
    recompute_progress_for_ege_attempt,
)
from app.services.project_files import SavedProjectFile  # общий тип "сохранённый файл"
from app.services.tree_rules import validate_parent


def log_file_download(db: Session, actor_id: Optional[int], object_type: str, object_id: int, filename: str) -> None:
    """Этап 11 (ТЗ) — "логировать скачивания" приватных файлов (сдачи
    проектов, фото к ОГЭ). Переиспользует AuditEvent — отдельная таблица для
    одного только этого факта была бы избыточна."""
    db.add(AuditEvent(
        actor_id=actor_id, action="file_download", object_type=object_type, object_id=object_id,
        meta={"filename": filename},
    ))
    db.commit()


def get_course_or_404(db: Session, course_id: int) -> Course:
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")
    return course


def ensure_course_owner(course: Course, staff: User, *, allow_teacher: bool = False) -> None:
    """RBAC-002: методист получает доступ только к курсам, которые создал
    сам — не ко всем курсам платформы. Admin — без ограничений; teacher сюда
    по умолчанию не должен попадать (мутирующие эндпоинты курса на стороне
    LMS гейтятся codelab.manage, которым обладает только методист).
    allow_teacher=True — для read-only эндпоинтов, где тренеру нужно видеть
    задачу целиком (включая скрытые тесты) при разборе посылки ученика,
    аналогично list_courses, где teacher уже видит все опубликованные курсы."""
    if staff.role == "admin":
        return
    if allow_teacher and staff.role == "teacher":
        return
    if course.created_by_id != staff.id:
        raise HTTPException(status_code=403, detail="Курс создан другим методистом — нет доступа")


def get_course_for_submission(db: Session, submission_id: int) -> Optional[Course]:
    """None, если задача посылки ни к одному курсу не привязана (например,
    прогон вне дерева) — тогда владельца проверить нечем, пропускаем."""
    submission = db.query(Submission).filter(Submission.id == submission_id).first()
    if not submission:
        return None
    item = (
        db.query(LearningItem)
        .filter(LearningItem.problem_revision_id == submission.problem_revision_id)
        .first()
    )
    if not item:
        return None
    version = db.query(CourseVersion).filter(CourseVersion.id == item.course_version_id).first()
    return db.query(Course).filter(Course.id == version.course_id).first() if version else None


def get_course_for_item(db: Session, item_id: int) -> tuple[LearningItem, Course]:
    item = db.query(LearningItem).filter(LearningItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Элемент не найден")
    version = db.query(CourseVersion).filter(CourseVersion.id == item.course_version_id).first()
    course = db.query(Course).filter(Course.id == version.course_id).first() if version else None
    if not course:
        raise HTTPException(status_code=404, detail="Курс элемента не найден")
    return item, course


def get_draft_version(db: Session, course_id: int) -> CourseVersion:
    """Черновик — версия без published_at, последняя по номеру (LMS-006:
    изменение черновика не должно менять уже опубликованную версию)."""
    version = (
        db.query(CourseVersion)
        .filter(CourseVersion.course_id == course_id, CourseVersion.published_at.is_(None))
        .order_by(CourseVersion.version_number.desc())
        .first()
    )
    if not version:
        raise HTTPException(status_code=409, detail="У курса нет открытого черновика для редактирования")
    return version


def get_draft_status(db: Session, course_id: int) -> dict:
    """Возвращает, отличается ли текущий черновик от активной версии.
    Сопоставление делается по source_item_id, поэтому новые ID после
    публикации не считаются изменением сами по себе."""
    course = get_course_or_404(db, course_id)
    draft = get_draft_version(db, course_id)
    active = db.query(CourseVersion).filter(CourseVersion.id == course.active_version_id).first() if course.active_version_id else None
    if not active:
        has_changes = db.query(LearningItem).filter(LearningItem.course_version_id == draft.id).count() > 0
        return {"course_id": course_id, "active_version_number": None, "draft_version_number": draft.version_number, "has_unpublished_changes": has_changes}

    active_items = db.query(LearningItem).filter(LearningItem.course_version_id == active.id).all()
    draft_items = db.query(LearningItem).filter(LearningItem.course_version_id == draft.id).all()
    active_by_id = {item.id: item for item in active_items}
    draft_by_id = {item.id: item for item in draft_items}
    represented_active_ids: set[int] = set()
    comparable = (
        "type", "title", "description", "content", "is_required", "weight", "position",
        "unlock_rules", "problem_revision_id", "is_archived", "steps", "quiz_questions",
        "oge_answer", "oge_max_attempts", "oge_allow_retry_after_success",
        "oge_show_result_immediately", "oge_show_correct_answer", "due_at", "embed_editor",
    )
    has_changes = len(active_items) != len(draft_items)
    for draft_item in draft_items:
        source_id = draft_item.source_item_id
        active_item = active_by_id.get(source_id) if source_id else None
        if not active_item:
            has_changes = True
            continue
        represented_active_ids.add(active_item.id)
        for field in comparable:
            value = getattr(draft_item, field)
            if field == "unlock_rules" and value and value.get("after_item_id") in draft_by_id:
                value = {**value, "after_item_id": draft_by_id[value["after_item_id"]].source_item_id}
            if value != getattr(active_item, field):
                has_changes = True
                break
        if draft_item.parent_id:
            draft_parent = draft_by_id.get(draft_item.parent_id)
            if not draft_parent or draft_parent.source_item_id != active_item.parent_id:
                has_changes = True
        elif active_item.parent_id is not None:
            has_changes = True

    if len(represented_active_ids) != len(active_items):
        has_changes = True
    return {
        "course_id": course_id,
        "active_version_number": active.version_number,
        "draft_version_number": draft.version_number,
        "has_unpublished_changes": has_changes,
    }


_HEAVY_ITEM_FIELDS = ("content", "steps", "quiz_questions", "oge_answer")


def lean_item_query(db: Session, version_id: int):
    """Fetch only metadata: do not fetch TOASTed content or lazy-load it accidentally."""
    return (db.query(LearningItem)
            .options(*(defer(getattr(LearningItem, field), raiseload=True) for field in _HEAVY_ITEM_FIELDS))
            .filter(LearningItem.course_version_id == version_id)
            .order_by(LearningItem.position))


def build_tree(
    items: list[LearningItem],
    unlocked_ids: set[int] | None = None,
    completed_ids: set[int] | None = None,
    lean: bool = False,
    turtle_aliases: dict[int, list[int]] | None = None,
) -> list[LearningItemTree]:
    """lean=True убирает тяжёлые поля (content/steps/quiz_questions/oge_answer)
    из каждого узла — для одного курса ОГЭ с инлайновыми base64-картинками в
    content дерево весило ~14МБ и таймаутило у методиста на медленном канале
    (конструктору нужен только список заголовков; полное содержимое — только
    при открытии конкретного элемента, см. GET /items/{item_id})."""
    # LearningItemOut (без "children") — иначе model_validate(item) читает
    # реальный ORM-relationship LearningItem.children и рекурсивно тянет его
    # из БД, задваивая узлы поверх дерева, которое мы строим вручную ниже.
    nodes = {}
    for i in items:
        if lean:
            # Never model_validate the ORM row first: Pydantic would fetch and
            # validate all deferred attributes, defeating the projection.
            data = {field: None if field in _HEAVY_ITEM_FIELDS else getattr(i, field)
                    for field in LearningItemOut.model_fields}
        else:
            data = LearningItemOut.model_validate(i).model_dump()
        nodes[i.id] = LearningItemTree(
            **data,
            children=[],
            is_lean=lean,
            unlocked=True if unlocked_ids is None else i.id in unlocked_ids,
            completed=False if completed_ids is None else i.id in completed_ids,
            turtle_draft_aliases=(turtle_aliases or {}).get(i.id, []),
        )
    roots: list[LearningItemTree] = []
    for item in items:
        node = nodes[item.id]
        if item.parent_id and item.parent_id in nodes:
            nodes[item.parent_id].children.append(node)
        else:
            roots.append(node)
    return roots


def _strip_quiz_answers(nodes: list[LearningItemTree]) -> None:
    """Правильные ответы (QuizOption.correct) не должны доходить до ученика
    ДО отправки попытки — иначе можно просто открыть вкладку "Сеть" и
    подсмотреть их в ответе дерева курса. LearningItemTree — общая модель
    для методиста и ученика, поэтому чистим её здесь, а не отдельной схемой."""
    for node in nodes:
        # quiz_questions заполнено только у type=quiz — проверяем сам факт
        # наличия данных, а не сравниваем node.type с "quiz": на уже
        # материализованном Pydantic-узле type может остаться экземпляром
        # LearningItemType (str-enum), а не гарантированно plain str.
        if node.quiz_questions:
            for q in node.quiz_questions:
                for opt in q.options:
                    opt.correct = False
                q.accepted_answers = []
        node.oge_answer = None
        _strip_quiz_answers(node.children)


def _propagate_structural_completion(nodes: list[LearningItemTree]) -> bool:
    """Родительские разделы (module/submodule/topic/subtopic) сами не имеют
    критерия прохождения — только организационная иерархия (см.
    LearningItemType) — поэтому их `completed` не участвует в
    completed_ids/is_item_passed выше, а выводится здесь снизу вверх:
    раздел "пройден", если пройдены ВСЕ его обязательные дочерние элементы
    (и в нём вообще есть хоть один обязательный элемент — иначе пустой или
    полностью необязательный раздел не должен ложно подсвечиваться
    зелёным). Возвращает True, если ХОТЯ БЫ ОДИН узел из nodes пройден —
    не используется вызывающим кодом верхнего уровня, но нужен для
    рекурсии по промежуточным уровням с одним дочерним узлом."""
    any_completed = False
    for node in nodes:
        if node.children:
            _propagate_structural_completion(node.children)
            required_children = [c for c in node.children if c.is_required]
            node.completed = bool(required_children) and all(c.completed for c in required_children)
        if node.completed:
            any_completed = True
    return any_completed


def _legacy_prerequisites(db: Session, items: list[LearningItem]) -> dict[int, int]:
    """Resolve stale prerequisite IDs through unique clone ancestry in this course."""
    current = {i.id for i in items}
    missing = {(i.unlock_rules or {}).get("after_item_id") for i in items} - current - {None}
    if not missing:
        return {}
    version = db.get(CourseVersion, items[0].course_version_id)
    parents = dict(db.query(LearningItem.id, LearningItem.source_item_id)
                   .join(CourseVersion, CourseVersion.id == LearningItem.course_version_id)
                   .filter(CourseVersion.course_id == version.course_id).all())
    candidates: dict[int, set[int]] = {}
    for item in items:
        ancestor = parents.get(item.id)
        seen = set()
        while ancestor in parents and ancestor not in seen:
            if ancestor in missing:
                candidates.setdefault(ancestor, set()).add(item.id)
            seen.add(ancestor)
            ancestor = parents.get(ancestor)
    return {old: next(iter(matches)) for old, matches in candidates.items() if len(matches) == 1}


MAX_TURTLE_DRAFT_ALIASES = 16


def _is_turtle_editor(item: LearningItem) -> bool:
    return item.type == LearningItemType.TURTLE_TASK or (
        item.type == LearningItemType.PROJECT and item.embed_editor == "turtle"
    )


def _turtle_draft_aliases(
    db: Session, course_id: int, items: list[LearningItem],
) -> dict[int, list[int]]:
    targets = [i for i in items if i.source_item_id and _is_turtle_editor(i)]
    if not targets:
        return {}

    # Одна выборка лёгких метаданных. Следуем только цепочке клонирования;
    # совпадение названий или позиции не означает одну и ту же работу.
    lineage = {
        row.id: row
        for row in db.query(LearningItem.id, LearningItem.source_item_id, LearningItem.type, CourseVersion.version_number)
        .join(CourseVersion, CourseVersion.id == LearningItem.course_version_id)
        .filter(CourseVersion.course_id == course_id, CourseVersion.published_at.is_not(None))
        .filter((LearningItem.type == LearningItemType.TURTLE_TASK)
                | ((LearningItem.type == LearningItemType.PROJECT) & (LearningItem.embed_editor == "turtle")))
        .all()
    }
    result: dict[int, list[int]] = {}
    for item in targets:
        aliases: list[int] = []
        current = lineage.get(item.id)
        while current is not None and len(aliases) < MAX_TURTLE_DRAFT_ALIASES:
            older = lineage.get(current.source_item_id)
            if older is None or older.type != current.type or older.version_number >= current.version_number:
                break
            aliases.append(older.id)
            current = older
        if aliases:
            result[item.id] = aliases
    return result


def build_student_tree(
    db: Session, user_id: int, items: list[LearningItem], *, turtle_alias_course_id: int | None = None,
    lean: bool = False,
) -> list[LearningItemTree]:
    items_by_id = {i.id: i for i in items}
    completed_ids = passed_item_ids(db, user_id, items)
    completed_ids.update(
        row.item_id
        for row in db.query(ItemCompletion.item_id).filter(
            ItemCompletion.user_id == user_id,
            ItemCompletion.item_id.in_(items_by_id),
        ).all()
    )
    legacy = _legacy_prerequisites(db, items)
    unlocked_ids = {
        i.id for i in items
        if not (after_id := (i.unlock_rules or {}).get("after_item_id"))
        or legacy.get(after_id, after_id) in completed_ids
    }
    # Архивация каскадится на всё поддерево при самом действии (см.
    # set_item_archived), поэтому фильтровать по собственному is_archived
    # здесь достаточно — не может остаться неархивный потомок архивного узла.
    visible_items = [i for i in items if not i.is_archived]
    hidden_results = {i.id for i in visible_items if i.type in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK)
                      and not i.oge_show_result_immediately}
    aliases = {} if turtle_alias_course_id is None else _turtle_draft_aliases(
        db, turtle_alias_course_id, [item for item in visible_items if item.id in unlocked_ids],
    )
    tree = build_tree(visible_items, unlocked_ids, completed_ids - hidden_results, lean=lean, turtle_aliases=aliases)
    _propagate_structural_completion(tree)
    _strip_quiz_answers(tree)
    return tree


def require_student_course_enrollment(db: Session, course_id: int, user_id: int) -> None:
    # Match the established project/step-checks authorization: enrollment is
    # scoped to the course, not an old version after republishing.
    if not db.query(Enrollment.id).filter(
        Enrollment.user_id == user_id,
        Enrollment.course_id == course_id,
        Enrollment.status == EnrollmentStatus.ACTIVE,
    ).first():
        raise HTTPException(status_code=403, detail="Вы не записаны на этот курс")


def get_student_item(db: Session, course: Course, user_id: int, item_id: int) -> LearningItemTree:
    """Authorize against the published metadata, then fetch one unlocked leaf."""
    require_student_course_enrollment(db, course.id, user_id)
    if not course.active_version_id:
        raise HTTPException(status_code=404, detail="Курс ещё не опубликован")
    items = lean_item_query(db, course.active_version_id).all()
    # Exclude foreign, previous-version and archived items before resolving
    # progress; never fetch their full content, even on a direct API request.
    if not any(item.id == item_id and not item.is_archived for item in items):
        raise HTTPException(status_code=404, detail="Элемент курса не найден")
    pending = list(build_student_tree(db, user_id, items, turtle_alias_course_id=course.id, lean=True))
    while pending:
        node = pending.pop()
        if node.id == item_id:
            break
        pending.extend(node.children)
    else:
        raise HTTPException(status_code=404, detail="Элемент курса не найден")
    if not node.unlocked:
        raise HTTPException(status_code=403, detail="Элемент курса пока недоступен")
    item = (db.query(LearningItem).populate_existing()
            .filter(LearningItem.id == item_id,
                    LearningItem.course_version_id == course.active_version_id,
                    LearningItem.is_archived.is_(False)).first())
    if item is None:
        raise HTTPException(status_code=404, detail="Элемент курса не найден")
    detail = LearningItemTree(**LearningItemOut.model_validate(item).model_dump(),
                              children=[], unlocked=node.unlocked, completed=node.completed,
                              turtle_draft_aliases=node.turtle_draft_aliases)
    _strip_quiz_answers([detail])
    return detail


def get_preview_tree(db: Session, course_id: int, staff_id: int) -> list[LearningItemTree]:
    """Этап 5 (ТЗ) — «Предпросмотр как ученик»: та же сборка, что видит
    настоящий студент (build_student_tree), но по ЧЕРНОВИКУ курса, а не по
    опубликованной версии — методист должен увидеть курс таким, каким он
    станет ПОСЛЕ публикации, не дожидаясь её. staff_id используется как
    user_id для прогресса/попыток — у черновика свои id элементов (отдельные
    от уже опубликованной версии), так что ни один реальный прогресс
    методиста под них подставиться не может: это всегда "чистый" старт."""
    version = get_draft_version(db, course_id)
    items = (
        db.query(LearningItem)
        .filter(LearningItem.course_version_id == version.id)
        .order_by(LearningItem.position)
        .all()
    )
    return build_student_tree(db, staff_id, items)


def _get_draft_item_for_preview(db: Session, course_id: int, item_id: int) -> LearningItem:
    """Проверяет, что item_id реально принадлежит черновику ЭТОГО курса —
    иначе методист — владелец курса A мог бы подсунуть item_id из курса B
    (к которому у него нет доступа) в preview-эндпоинт и получить его
    правильный ответ."""
    version = get_draft_version(db, course_id)
    item = db.query(LearningItem).filter(
        LearningItem.id == item_id, LearningItem.course_version_id == version.id,
    ).first()
    if not item:
        raise HTTPException(status_code=404, detail="Элемент не найден в черновике этого курса")
    return item


def preview_check_oge_answer(db: Session, course_id: int, item_id: int, answer: str) -> bool:
    """Проверка ответа ОГЭ для предпросмотра — НИЧЕГО не пишет в базу (ни
    OgeAttempt, ни прогресс), в отличие от submit_oge_attempt."""
    item = _get_draft_item_for_preview(db, course_id, item_id)
    if not item or item.type not in (LearningItemType.OGE_TASK, LearningItemType.EGE_TASK):
        raise HTTPException(status_code=404, detail="Экзаменационное задание не найдено")
    return check_oge_answer(item.oge_answer or {}, str(answer))


def preview_check_quiz_answer(db: Session, course_id: int, item_id: int, answers: list[object]) -> float:
    """Проверка теста для предпросмотра — НИЧЕГО не пишет в базу, в отличие
    от submit_quiz_attempt."""
    item = _get_draft_item_for_preview(db, course_id, item_id)
    if item.type != LearningItemType.QUIZ:
        raise HTTPException(status_code=404, detail="Тест не найден")
    return _score_quiz_attempt(item.quiz_questions or [], answers)


def mark_content_item_completed(db: Session, user_id: int, item: LearningItem) -> None:
    """Отмечает материал пройденным — по явному действию ученика (кнопка
    "Дальше"/"Изучено"/"Отметить выполненным" на фронте), не просто по факту
    открытия страницы.

    Структурные узлы и оцениваемые типы (task/quiz/project) не закрываются
    этим методом — у них есть объективный критерий прохождения (полный балл
    / статус "принято"), см. is_item_passed в progress_calc.py. Snap!/
    GDevelop/Черепашка сюда входят — для них пока нет автопроверки (README),
    поэтому это единственный способ когда-либо получить зелёную отметку.
    """
    completable_types = {
        LearningItemType.THEORY,
        LearningItemType.VIDEO,
        LearningItemType.FILE,
        LearningItemType.LINK,
        LearningItemType.MANUAL,
        LearningItemType.CHECKPOINT,
        LearningItemType.SNAP_TASK,
        LearningItemType.GDEVELOP_TASK,
        LearningItemType.TURTLE_TASK,
    }
    if item.type not in completable_types:
        return
    exists = db.query(ItemCompletion.id).filter(
        ItemCompletion.user_id == user_id,
        ItemCompletion.item_id == item.id,
    ).first()
    if not exists:
        from app.services.interactive_progress import require_enhanced_workshop_completion
        require_enhanced_workshop_completion(db, user_id, item)
        db.add(ItemCompletion(user_id=user_id, item_id=item.id))
        db.commit()


def get_step_checks(db: Session, user_id: int, item: LearningItem) -> list[bool]:
    """Возвращает чек-лист ровно длины steps, не доверяя данным клиента."""
    steps = item.steps or []
    row = db.query(ItemCompletion).filter(
        ItemCompletion.user_id == user_id, ItemCompletion.item_id == item.id,
    ).first()
    saved = row.step_checks if row and isinstance(row.step_checks, list) else []
    return [bool(saved[i]) if i < len(saved) else False for i in range(len(steps))]


def update_step_check(db: Session, user_id: int, item: LearningItem, step_index: int, checked: bool) -> list[bool]:
    if not item.steps or step_index < 0 or step_index >= len(item.steps):
        raise HTTPException(status_code=422, detail="Недопустимый номер шага")
    row = db.query(ItemCompletion).filter(
        ItemCompletion.user_id == user_id, ItemCompletion.item_id == item.id,
    ).first()
    if not row:
        row = ItemCompletion(user_id=user_id, item_id=item.id, step_checks=[])
        db.add(row)
        db.flush()
    checks = get_step_checks(db, user_id, item)
    checks[step_index] = checked
    row.step_checks = checks
    db.commit()
    return checks


def create_course(db: Session, payload: CourseCreate, created_by_id: int | None) -> Course:
    course = Course(title=payload.title, slug=payload.slug, description=payload.description, created_by_id=created_by_id)
    db.add(course)
    db.flush()
    db.add(CourseVersion(course_id=course.id, version_number=1))
    db.commit()
    db.refresh(course)
    return course


def update_course(db: Session, course_id: int, payload: CourseUpdate) -> Course:
    course = get_course_or_404(db, course_id)
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(course, field, value)
    db.commit()
    db.refresh(course)
    return course


def set_course_archived(db: Session, course_id: int, archived: bool) -> Course:
    course = get_course_or_404(db, course_id)
    course.is_archived = archived
    db.commit()
    db.refresh(course)
    return course


def delete_course(db: Session, course_id: int) -> None:
    """Удалить курс целиком можно, только пока он ни разу не публиковался —
    иначе у него могли появиться реальные зачисления/посылки учеников, и снос
    их безвозвратно недопустим. Для уже публиковавшихся курсов — только
    архивация (set_course_archived), не удаление."""
    course = get_course_or_404(db, course_id)
    if course.status != CourseStatus.DRAFT:
        raise HTTPException(
            status_code=409,
            detail="Курс уже публиковался — удалить нельзя, только архивировать",
        )

    version_ids = [v.id for v in db.query(CourseVersion).filter(CourseVersion.course_id == course_id).all()]
    problem_revision_ids = [
        pid for (pid,) in db.query(LearningItem.problem_revision_id)
        .filter(LearningItem.course_version_id.in_(version_ids), LearningItem.problem_revision_id.isnot(None))
        .all()
    ]
    if problem_revision_ids:
        db.query(Submission).filter(Submission.problem_revision_id.in_(problem_revision_ids)).delete(synchronize_session=False)
        db.query(ProblemRevision).filter(ProblemRevision.id.in_(problem_revision_ids)).delete(synchronize_session=False)
    db.query(LearningItem).filter(LearningItem.course_version_id.in_(version_ids)).delete(synchronize_session=False)
    db.query(CourseVersion).filter(CourseVersion.course_id == course_id).delete(synchronize_session=False)
    db.delete(course)
    db.commit()


def create_task(db: Session, course_id: int, payload: ProblemRevisionCreate, author_id: int | None) -> ProblemRevision:
    """Создаёт задачу (первую ревизию — task_id сквозной по всей платформе,
    не по курсу, TASK-006). Привязка к дереву — create_item с type="task"."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    last = db.query(ProblemRevision).order_by(ProblemRevision.task_id.desc()).first()
    next_task_id = (last.task_id + 1) if last else 1
    revision = ProblemRevision(
        task_id=next_task_id,
        revision_number=1,
        author_id=author_id,
        **payload.model_dump(exclude={"tests"}),
        tests=[t.model_dump() for t in payload.tests],
    )
    db.add(revision)
    db.commit()
    db.refresh(revision)
    return revision


def get_task_or_404(db: Session, problem_revision_id: int) -> ProblemRevision:
    task = db.query(ProblemRevision).filter(ProblemRevision.id == problem_revision_id).first()
    if not task:
        raise HTTPException(status_code=404, detail="Задача не найдена")
    return task


def get_course_for_task(db: Session, problem_revision_id: int) -> Optional[Course]:
    """None — задача создана, но ещё ни к одному элементу дерева не
    привязана (create_task отдельно от create_item, TASK-006): владельца
    проверить нечем, дальше решает вызывающий код."""
    item = db.query(LearningItem).filter(LearningItem.problem_revision_id == problem_revision_id).first()
    if not item:
        return None
    version = db.query(CourseVersion).filter(CourseVersion.id == item.course_version_id).first()
    return db.query(Course).filter(Course.id == version.course_id).first() if version else None


def update_task(db: Session, problem_revision_id: int, payload: ProblemRevisionCreate) -> ProblemRevision:
    """Правки применяются к СУЩЕСТВУЮЩЕЙ ревизии на месте (не создают новую) —
    так массовая перепроверка (TASK-007, rerun_submissions) после починки
    тестов действительно перепроверяет посылки по исправленным тестам: они
    хранят problem_revision_id, а не копию тестов на момент отправки."""
    task = get_task_or_404(db, problem_revision_id)
    for field, value in payload.model_dump(exclude={"tests"}).items():
        setattr(task, field, value)
    task.tests = [t.model_dump() for t in payload.tests]
    db.commit()
    db.refresh(task)
    return task


def to_student_problem_out(db: Session, task: ProblemRevision, user: User) -> ProblemRevisionStudentOut:
    """STU-003: студент не должен получить вход/эталонный вывод скрытых
    тестов (иначе можно захардкодить решение под конкретный скрытый набор,
    не решая задачу) — отдаём только is_hidden=False.

    IDE-002: вместе с условием отдаём последний сохранённый код студента по
    ЭТОЙ задаче (Draft) — раньше нигде не читался, поэтому редактор на
    фронте просто оставлял то, что было напечатано для предыдущей задачи."""
    visible = [ProblemTestOut(**t) for t in (task.tests or []) if not t.get("is_hidden")]
    draft = (
        db.query(Draft)
        .filter(Draft.user_id == user.id, Draft.problem_revision_id == task.id)
        .first()
    )
    return ProblemRevisionStudentOut(
        id=task.id,
        title=task.title,
        statement=task.statement,
        input_format=task.input_format,
        output_format=task.output_format,
        constraints=task.constraints,
        time_limit_ms=task.time_limit_ms,
        memory_limit_mb=task.memory_limit_mb,
        language=task.language,
        allowed_libraries=task.allowed_libraries,
        visible_tests=visible,
        hints=[str(h) for h in (task.hints or []) if str(h).strip()],
        template_code=task.template_code,
        draft_code=draft.code if draft else None,
        draft_updated_at=draft.updated_at if draft else None,
    )


def _score_quiz_attempt(questions: list[dict], answers: list[object]) -> float:
    """Вопрос засчитан, только если отмечено ровно множество правильных
    вариантов — не больше и не меньше (иначе можно набрать балл, отметив
    вообще все варианты). Итог — % полностью верно отвеченных вопросов."""
    if not questions:
        return 0.0
    correct_count = 0
    for i, q in enumerate(questions):
        if q.get("kind", "choice") == "short_text":
            actual = str(answers[i] if i < len(answers) else "").strip()
            accepted = [str(value).strip() for value in (q.get("accepted_answers") or [])]
            if not q.get("case_sensitive"):
                actual = actual.casefold()
                accepted = [value.casefold() for value in accepted]
            if q.get("ignore_spaces", True):
                actual = "".join(actual.split())
                accepted = ["".join(value.split()) for value in accepted]
            is_correct = bool(actual) and actual in accepted
        else:
            correct_indices = {j for j, opt in enumerate(q.get("options") or []) if opt.get("correct")}
            selected = answers[i] if i < len(answers) and isinstance(answers[i], list) else []
            selected_indices = set(selected)
            is_correct = selected_indices == correct_indices
        if is_correct:
            correct_count += 1
    return round(100 * correct_count / len(questions), 2)


def submit_quiz_attempt(db: Session, item_id: int, user_id: int, answers: list[object]) -> QuizAttempt:
    item = db.query(LearningItem).filter(LearningItem.id == item_id).first()
    if not item or item.type != LearningItemType.QUIZ:
        raise HTTPException(status_code=404, detail="Тест не найден")

    score = _score_quiz_attempt(item.quiz_questions or [], answers)
    attempt = QuizAttempt(user_id=user_id, item_id=item_id, answers=answers, score=score)
    db.add(attempt)
    db.commit()
    db.refresh(attempt)

    recompute_progress_for_quiz_attempt(db, attempt)  # аналог GRD-005 для теста
    return attempt


def submit_oge_attempt(
    db: Session,
    item_id: int,
    user_id: int,
    answer: str,
    file: Optional[SavedProjectFile] = None,
    file_original_filename: Optional[str] = None,
) -> OgeAttempt:
    item = db.query(LearningItem).filter(LearningItem.id == item_id).first()
    if not item or item.type != LearningItemType.OGE_TASK:
        raise HTTPException(status_code=404, detail="Задание ОГЭ не найдено")

    # Этап 3 (ТЗ п.16.9) — лимит попыток и запрет повторной попытки после
    # правильного ответа. Проверяем ДО создания новой попытки, иначе лимит
    # можно обойти параллельными запросами на единицу (не критично здесь,
    # т.к. ученик отправляет попытки последовательно через форму).
    previous_attempts = (
        db.query(OgeAttempt)
        .filter(OgeAttempt.item_id == item_id, OgeAttempt.user_id == user_id)
        .all()
    )
    already_solved = any(a.score >= 100.0 for a in previous_attempts)
    if already_solved and not item.oge_allow_retry_after_success:
        raise HTTPException(status_code=422, detail="Повторная попытка недоступна." if not item.oge_show_result_immediately else "Задание уже решено, повторная попытка недоступна.")
    if item.oge_max_attempts is not None and len(previous_attempts) >= item.oge_max_attempts:
        raise HTTPException(status_code=422, detail="Вы использовали все доступные попытки.")

    is_correct = check_oge_answer(item.oge_answer or {}, str(answer))
    attempt = OgeAttempt(
        user_id=user_id, item_id=item_id, answer=str(answer),
        score=100.0 if is_correct else 0.0,
        file_stored_name=file.stored_name if file else None,
        file_original_filename=file_original_filename if file else None,
        file_content_type=file.content_type if file else None,
        file_size=file.size if file else None,
    )
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    # Эти поля не хранятся в OgeAttempt: они зависят от настроек конкретного
    # задания и попадают только в ответ текущей отправки.
    if item.oge_show_result_immediately and item.oge_show_correct_answer:
        attempt.correct_answer = _oge_answer_text(item.oge_answer)
    if item.oge_show_result_immediately:
        explanation = (item.oge_answer or {}).get("explanation") if isinstance(item.oge_answer, dict) else None
        attempt.explanation = explanation or None
    recompute_progress_for_oge_attempt(db, attempt)
    return attempt


def submit_ege_attempt(db: Session, item_id: int, user_id: int, answer: str) -> EgeAttempt:
    item = db.query(LearningItem).filter(LearningItem.id == item_id).first()
    if not item or item.type != LearningItemType.EGE_TASK:
        raise HTTPException(status_code=404, detail="Задание ЕГЭ не найдено")
    attempts = db.query(EgeAttempt).filter(EgeAttempt.item_id == item_id, EgeAttempt.user_id == user_id).all()
    if any(a.score >= 100 for a in attempts) and not item.oge_allow_retry_after_success:
        raise HTTPException(status_code=422, detail="Повторная попытка недоступна." if not item.oge_show_result_immediately else "Задание уже решено, повторная попытка недоступна.")
    if item.oge_max_attempts is not None and len(attempts) >= item.oge_max_attempts:
        raise HTTPException(status_code=422, detail="Вы использовали все доступные попытки.")
    is_correct = check_oge_answer(item.oge_answer or {}, str(answer))
    attempt = EgeAttempt(user_id=user_id, item_id=item_id, answer=str(answer), score=100.0 if is_correct else 0.0)
    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    if item.oge_show_result_immediately and item.oge_show_correct_answer:
        attempt.correct_answer = _oge_answer_text(item.oge_answer)
    if item.oge_show_result_immediately:
        attempt.explanation = (item.oge_answer or {}).get("explanation") if isinstance(item.oge_answer, dict) else None
    recompute_progress_for_ege_attempt(db, attempt)
    return attempt


def get_quiz_attempts(db: Session, item_id: int, user_id: int) -> list[QuizAttempt]:
    return (
        db.query(QuizAttempt)
        .filter(QuizAttempt.item_id == item_id, QuizAttempt.user_id == user_id)
        .order_by(QuizAttempt.created_at.desc())
        .all()
    )


def _oge_answer_text(oge_answer) -> str:
    """Текст правильного ответа независимо от формата входа — старый
    плоский str или новый OgeAnswerIn — только для проверки "не пусто"
    при создании/правке элемента."""
    if oge_answer is None:
        return ""
    if isinstance(oge_answer, str):
        return oge_answer
    if isinstance(oge_answer, dict):
        return str(oge_answer.get("answer", ""))
    return oge_answer.answer


def _normalize_oge_answer(oge_answer) -> Optional[dict]:
    """str на входе — старый плоский формат, сохраняем как раньше
    ({"answer": ...}, без "checker" — старое поведение сравнения в
    app/services/oge_checker.check_oge_answer). OgeAnswerIn — новый
    гибкий чекер, сохраняем все его поля как есть (ТЗ п.16.9)."""
    if oge_answer is None:
        return None
    if isinstance(oge_answer, str):
        return {"answer": oge_answer.strip()}
    return oge_answer.model_dump()


def create_item(db: Session, course_id: int, payload: LearningItemCreate) -> LearningItem:
    version = get_draft_version(db, course_id)

    try:
        item_type = LearningItemType(payload.type)
    except ValueError:
        raise HTTPException(status_code=422, detail=f"Неизвестный тип элемента: {payload.type}")

    if item_type == LearningItemType.TASK and not payload.problem_revision_id:
        raise HTTPException(status_code=422, detail="Для элемента типа task нужен problem_revision_id")
    if item_type in (LearningItemType.SNAP_TASK, LearningItemType.GDEVELOP_TASK, LearningItemType.TURTLE_TASK) and not payload.steps:
        raise HTTPException(status_code=422, detail=f"Для элемента типа {item_type.value} нужен хотя бы один этап (steps)")
    if item_type == LearningItemType.QUIZ and not payload.quiz_questions:
        raise HTTPException(status_code=422, detail="Для элемента типа quiz нужен хотя бы один вопрос (quiz_questions)")
    if item_type == LearningItemType.OGE_TASK and not _oge_answer_text(payload.oge_answer).strip():
        raise HTTPException(status_code=422, detail="Для элемента типа oge_task нужен правильный ответ (oge_answer)")

    parent: Optional[LearningItem] = None
    if payload.parent_id is not None:
        parent = (
            db.query(LearningItem)
            .filter(LearningItem.id == payload.parent_id, LearningItem.course_version_id == version.id)
            .first()
        )
        if not parent:
            raise HTTPException(status_code=404, detail="Родительский элемент не найден в черновике этого курса")

    validate_parent(item_type, parent)

    item = LearningItem(
        course_version_id=version.id,
        parent_id=payload.parent_id,
        type=item_type,
        title=payload.title,
        description=payload.description,
        content=payload.content,
        is_required=payload.is_required,
        weight=payload.weight,
        position=payload.position,
        unlock_rules=payload.unlock_rules,
        problem_revision_id=payload.problem_revision_id,
        steps=[s.model_dump() for s in payload.steps] if payload.steps else None,
        quiz_questions=[q.model_dump() for q in payload.quiz_questions] if payload.quiz_questions else None,
        oge_answer=_normalize_oge_answer(payload.oge_answer),
        oge_max_attempts=payload.oge_max_attempts,
        oge_allow_retry_after_success=payload.oge_allow_retry_after_success,
        oge_show_result_immediately=payload.oge_show_result_immediately,
        oge_show_correct_answer=payload.oge_show_correct_answer,
        due_at=payload.due_at,
        embed_editor=payload.embed_editor,
    )
    db.add(item)
    db.commit()
    db.refresh(item)
    return item


def _get_draft_item_or_404(db: Session, item_id: int) -> LearningItem:
    item = db.query(LearningItem).filter(LearningItem.id == item_id).first()
    if not item:
        raise HTTPException(status_code=404, detail="Элемент не найден")
    version = db.query(CourseVersion).filter(CourseVersion.id == item.course_version_id).first()
    if version and version.published_at is not None:
        raise HTTPException(status_code=409, detail="Нельзя менять уже опубликованную версию курса")
    return item


def _collect_descendant_ids(db: Session, root_id: int) -> list[int]:
    """Обход в ширину — id возвращаются уровень за уровнем (родители раньше
    своих детей), это важно для порядка каскадного удаления ниже."""
    all_ids: list[int] = []
    frontier = [root_id]
    while frontier:
        children = db.query(LearningItem.id).filter(LearningItem.parent_id.in_(frontier)).all()
        child_ids = [c.id for c in children]
        all_ids.extend(child_ids)
        frontier = child_ids
    return all_ids


def update_item(db: Session, item_id: int, payload: LearningItemUpdate) -> LearningItem:
    item = _get_draft_item_or_404(db, item_id)

    updates = payload.model_dump(exclude_unset=True)
    if "oge_answer" in updates and updates["oge_answer"] is not None:
        raw = updates["oge_answer"]
        # model_dump() уже развернул OgeAnswerIn в dict; str — старый плоский
        # формат, оборачиваем как раньше (ТЗ п.16.9 — обратная совместимость).
        updates["oge_answer"] = {**(item.oge_answer or {}), "answer": raw.strip()} if isinstance(raw, str) else raw
    if "parent_id" in updates or "type" in updates:
        new_parent_id = updates.get("parent_id", item.parent_id)
        if new_parent_id == item_id:
            raise HTTPException(status_code=422, detail="Элемент не может быть родителем самому себе")
        new_parent = db.query(LearningItem).filter(LearningItem.id == new_parent_id).first() if new_parent_id is not None else None
        if new_parent_id is not None and not new_parent:
            raise HTTPException(status_code=404, detail="Родительский элемент не найден")
        if new_parent is not None and new_parent.id in _collect_descendant_ids(db, item_id):
            raise HTTPException(status_code=422, detail="Нельзя переместить узел внутрь его же поддерева")
        try:
            new_type = LearningItemType(updates.get("type", item.type))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Неизвестный тип элемента") from exc
        validate_parent(new_type, new_parent)
        updates["type"] = new_type

    for field, value in updates.items():
        setattr(item, field, value)
    db.commit()
    db.refresh(item)
    return item


def delete_item(db: Session, item_id: int) -> None:
    """Каскадно удаляет узел вместе со всем поддеревом (иерархия
    Модуль/Подмодуль/Тема/Подтема — снос ветки целиком, по решению
    владельца продукта 2026-09-22). Порядок — от листьев к корню, иначе
    self-referential FK parent_id не даст удалить родителя раньше детей."""
    item = _get_draft_item_or_404(db, item_id)

    descendant_ids = _collect_descendant_ids(db, item_id)
    for descendant_id in reversed(descendant_ids):
        db.query(LearningItem).filter(LearningItem.id == descendant_id).delete()
    db.delete(item)
    db.commit()


def set_item_archived(db: Session, item_id: int, archived: bool) -> LearningItem:
    """Архивация каскадится на всё поддерево — скрытая тема прячет и все
    свои подтемы/материалы, не только себя (симметрично delete_item)."""
    item = _get_draft_item_or_404(db, item_id)

    ids = [item_id, *_collect_descendant_ids(db, item_id)]
    db.query(LearningItem).filter(LearningItem.id.in_(ids)).update({"is_archived": archived}, synchronize_session=False)
    db.commit()
    db.refresh(item)
    return item


def _match_item_trees(old_items: list[LearningItem], new_items: list[LearningItem]) -> dict[int, int]:
    """Сопоставляет айтемы старой и новой версии курса топ-даун по (type,
    title) среди "братьев" под уже сопоставленным родителем — используется,
    когда source_item_id ещё не проставлен (первая публикация после того,
    как это поле появилось). Работает надёжно, пока структура курса между
    публикациями не менялась (типичный сценарий "republish без правок");
    несопоставленные айтемы просто не переносим — лучше оставить посылку
    недоступной, чем привязать её не к тому элементу."""
    old_children: dict[Optional[int], list[LearningItem]] = {}
    for i in old_items:
        old_children.setdefault(i.parent_id, []).append(i)
    new_children: dict[Optional[int], list[LearningItem]] = {}
    for i in new_items:
        new_children.setdefault(i.parent_id, []).append(i)
    for bucket in old_children.values():
        bucket.sort(key=lambda i: i.position)
    for bucket in new_children.values():
        bucket.sort(key=lambda i: i.position)

    mapping: dict[int, int] = {}

    def walk(old_parent_id: Optional[int], new_parent_id: Optional[int]) -> None:
        used_new_ids: set[int] = set()
        for old in old_children.get(old_parent_id, []):
            candidate = next(
                (
                    n for n in new_children.get(new_parent_id, [])
                    if n.id not in used_new_ids and n.type == old.type and n.title == old.title
                ),
                None,
            )
            if candidate is None:
                continue
            used_new_ids.add(candidate.id)
            mapping[old.id] = candidate.id
            walk(old.id, candidate.id)

    walk(None, None)
    return mapping


def _carry_over_student_data(db: Session, old_version_id: int, new_version_id: int) -> None:
    """Переносит ProjectSubmission.learning_item_id, ItemCompletion.item_id и
    Enrollment.last_item_id со старой активной версии курса на новую —
    иначе при каждой повторной публикации они остаются жёстко привязаны к
    айтемам версии, которая только что перестала быть активной, и
    "пропадают" из всех выборок, фильтрующих по course.active_version_id
    (list_course_submissions, "продолжить обучение" и т.п.)."""
    old_items = db.query(LearningItem).filter(LearningItem.course_version_id == old_version_id).all()
    new_items = db.query(LearningItem).filter(LearningItem.course_version_id == new_version_id).all()
    if not old_items or not new_items:
        return

    mapping = {i.source_item_id: i.id for i in new_items if i.source_item_id}
    unmatched_old = [i for i in old_items if i.id not in mapping]
    if unmatched_old:
        matched_new_ids = set(mapping.values())
        remaining_new = [i for i in new_items if i.id not in matched_new_ids]
        mapping.update(_match_item_trees(unmatched_old, remaining_new))
    if not mapping:
        return

    old_by_id = {i.id: i for i in old_items}
    new_by_id = {i.id: i for i in new_items}
    for old_id, new_id in mapping.items():
        old, new = old_by_id.get(old_id), new_by_id[new_id]
        if old is None or old.type != new.type:
            continue
        model = {LearningItemType.OGE_TASK: OgeAttempt, LearningItemType.EGE_TASK: EgeAttempt,
                 LearningItemType.QUIZ: QuizAttempt}.get(old.type)
        if model:
            # Preserve attempts and limits only for the same assessment.
            if (old.content, old.description, old.quiz_questions, old.oge_answer) != (
                new.content, new.description, new.quiz_questions, new.oge_answer
            ):
                continue
            db.query(model).filter(model.item_id == old_id).update(
                {"item_id": new_id}, synchronize_session=False
            )
        db.query(ProjectSubmission).filter(ProjectSubmission.learning_item_id == old_id).update(
            {"learning_item_id": new_id}, synchronize_session=False
        )
        db.query(ItemCompletion).filter(ItemCompletion.item_id == old_id).update(
            {"item_id": new_id}, synchronize_session=False
        )
        db.query(Enrollment).filter(Enrollment.last_item_id == old_id).update(
            {"last_item_id": new_id}, synchronize_session=False
        )


async def publish_course(db: Session, course_id: int, actor_id: int | None) -> Course:
    """Validate and promote a draft in the same transaction as student progress."""
    from app.services.course_validator import normalize_draft_positions, validate_course_before_publish
    course = db.query(Course).filter(Course.id == course_id).with_for_update().first()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")
    draft = get_draft_version(db, course_id)
    items = db.query(LearningItem).filter_by(course_version_id=draft.id).all()
    legacy = _legacy_prerequisites(db, items)
    for item in items:
        after = (item.unlock_rules or {}).get("after_item_id")
        if after in legacy:
            item.unlock_rules = {**item.unlock_rules, "after_item_id": legacy[after]}
    db.flush()
    normalize_draft_positions(db, course_id, commit=False)
    errors = validate_course_before_publish(db, course_id)
    if errors:
        raise HTTPException(status_code=422, detail={"valid": False, "errors": [e.__dict__ for e in errors], "warnings": []})

    # Переключение active_version_id ниже осиротит ProjectSubmission/
    # ItemCompletion/Enrollment.last_item_id, привязанные к айтемам версии,
    # которая сейчас активна — переносим их на айтемы черновика ДО
    # переключения (см. _carry_over_student_data).
    previous_active_version_id = course.active_version_id
    if previous_active_version_id and previous_active_version_id != draft.id:
        _carry_over_student_data(db, previous_active_version_id, draft.id)

    draft.published_at = datetime.now(timezone.utc)
    course.active_version_id = draft.id
    course.status = CourseStatus.PUBLISHED
    db.flush()

    enrollments = (db.query(Enrollment)
                   .filter(Enrollment.course_id == course_id, Enrollment.status == EnrollmentStatus.ACTIVE)
                   .populate_existing().all())
    for enrollment in enrollments:
        enrollment.course_version_id = draft.id
        _recompute_course_progress(db, enrollment, commit=False)
    db.flush()

    new_version = CourseVersion(course_id=course.id, version_number=draft.version_number + 1)
    db.add(new_version)
    db.flush()

    _clone_items_to_version(db, draft.id, new_version.id)

    db.add(AuditEvent(actor_id=actor_id, action="course_publish", object_type="course", object_id=course.id, meta={"version_id": draft.id}))
    db.commit()
    db.refresh(course)

    await notify_course_webhook(course, "published")
    return course


def _clone_items_to_version(db: Session, source_version_id: int, target_version_id: int) -> int:
    """Клонирует дерево без изменения исходной версии."""
    old_items = db.query(LearningItem).filter(
        LearningItem.course_version_id == source_version_id
    ).order_by(LearningItem.id).all()
    id_map: dict[int, int] = {}
    for old in old_items:
        clone = LearningItem(
            course_version_id=target_version_id, parent_id=None,
            type=old.type, title=old.title, description=old.description, content=old.content,
            is_required=old.is_required, weight=old.weight, position=old.position,
            unlock_rules=old.unlock_rules, problem_revision_id=old.problem_revision_id,
            is_archived=old.is_archived, steps=old.steps, quiz_questions=old.quiz_questions,
            oge_answer=old.oge_answer, oge_max_attempts=old.oge_max_attempts,
            oge_allow_retry_after_success=old.oge_allow_retry_after_success,
            oge_show_result_immediately=old.oge_show_result_immediately,
            oge_show_correct_answer=old.oge_show_correct_answer, due_at=old.due_at,
            embed_editor=old.embed_editor, source_item_id=old.id,
        )
        db.add(clone)
        db.flush()
        id_map[old.id] = clone.id
    for old in old_items:
        after = (old.unlock_rules or {}).get("after_item_id")
        if after in id_map:
            db.query(LearningItem).filter(LearningItem.id == id_map[old.id]).update(
                {"unlock_rules": {**old.unlock_rules, "after_item_id": id_map[after]}}
            )
        if old.parent_id in id_map:
            db.query(LearningItem).filter(LearningItem.id == id_map[old.id]).update(
                {"parent_id": id_map[old.parent_id]}
            )
    return len(old_items)


def restore_draft_from_active(db: Session, course_id: int, actor_id: int | None) -> CourseVersion:
    """Восстанавливает только пустой черновик из активной версии."""
    course = get_course_or_404(db, course_id)
    draft = get_draft_version(db, course_id)
    active = db.query(CourseVersion).filter(CourseVersion.id == course.active_version_id).first() if course.active_version_id else None
    if not active:
        raise HTTPException(status_code=409, detail="У курса нет опубликованной версии")
    if db.query(LearningItem).filter(LearningItem.course_version_id == draft.id).count():
        raise HTTPException(status_code=409, detail="Черновик уже содержит элементы")
    cloned = _clone_items_to_version(db, active.id, draft.id)
    db.add(AuditEvent(actor_id=actor_id, action="course_restore_draft", object_type="course", object_id=course.id,
                      meta={"source_version_id": active.id, "draft_version_id": draft.id, "items": cloned}))
    db.commit()
    db.refresh(draft)
    return draft


async def auto_publish_item(db: Session, course_id: int, item_id: int, actor_id: int | None) -> LearningItem:
    """Публикует изменение элемента и возвращает его новый ID в открытом
    черновике. Это сохраняет контракт конструктора: следующий запрос может
    использовать parent_id из ответа, несмотря на клонирование версий."""
    await publish_course(db, course_id, actor_id=actor_id)
    draft = get_draft_version(db, course_id)
    clone = (
        db.query(LearningItem)
        .filter(LearningItem.course_version_id == draft.id, LearningItem.source_item_id == item_id)
        .first()
    )
    return clone or db.query(LearningItem).filter(LearningItem.id == item_id).first()


def rerun_submissions(db: Session, course_id: int, submission_ids: list[int]) -> int:
    """TASK-007: массовая перепроверка после исправления тестов задачи.
    Учитываются только посылки, чьи задачи реально принадлежат этому курсу
    (любой версии) — не позволяет переставить в очередь чужие посылки,
    даже если их id угадать."""
    version_ids = [v.id for v in db.query(CourseVersion).filter(CourseVersion.course_id == course_id)]
    problem_ids = {
        i.problem_revision_id
        for i in db.query(LearningItem).filter(
            LearningItem.course_version_id.in_(version_ids), LearningItem.type == LearningItemType.TASK
        )
        if i.problem_revision_id
    }
    if not problem_ids:
        return 0

    submissions = (
        db.query(Submission)
        .filter(Submission.id.in_(submission_ids), Submission.problem_revision_id.in_(problem_ids))
        .all()
    )
    for s in submissions:
        s.status = SubmissionStatus.QUEUED
        s.priority = 10
        s.verdict = None
        s.score = None
        s.stdout = None
        s.stderr = None
    db.commit()
    return len(submissions)


def list_course_submissions(db: Session, course_id: int) -> list[SubmissionReviewOut]:
    """TCH-001/003: посылки по задачам активной (опубликованной) версии
    курса — преподаватель просматривает исходный код и результаты. Версия
    методиста-черновика намеренно не включается — там ещё нет реальных
    зачислений и посылок учеников."""
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")
    if not course.active_version_id:
        return []

    task_items = (
        db.query(LearningItem)
        .filter(LearningItem.course_version_id == course.active_version_id, LearningItem.type == LearningItemType.TASK)
        .all()
    )
    problem_to_title = {i.problem_revision_id: i.title for i in task_items if i.problem_revision_id}
    if not problem_to_title:
        return []

    submissions = (
        db.query(Submission)
        .filter(Submission.problem_revision_id.in_(problem_to_title.keys()))
        .order_by(Submission.created_at.desc())
        .all()
    )
    user_ids = {s.user_id for s in submissions}
    users_by_id = {u.id: u for u in db.query(User).filter(User.id.in_(user_ids)).all()}

    return [
        SubmissionReviewOut(
            submission_id=s.id,
            student_external_ref=users_by_id[s.user_id].external_ref if s.user_id in users_by_id else "?",
            student_full_name=users_by_id[s.user_id].full_name if s.user_id in users_by_id else "?",
            item_title=problem_to_title.get(s.problem_revision_id, f"Задача {s.problem_revision_id}"),
            code=s.code,
            status=s.status.value,
            verdict=s.verdict.value if s.verdict else None,
            score=s.score,
            manual_score_override=s.manual_score_override,
            manual_comment=s.manual_comment,
            created_at=s.created_at,
            problem_revision_id=s.problem_revision_id,
        )
        for s in submissions
    ]


async def unpublish_course(db: Session, course_id: int, actor_id: int | None) -> Course:
    course = db.query(Course).filter(Course.id == course_id).first()
    if not course:
        raise HTTPException(status_code=404, detail="Курс не найден")

    course.status = CourseStatus.ARCHIVED
    db.add(AuditEvent(actor_id=actor_id, action="course_unpublish", object_type="course", object_id=course.id))
    db.commit()
    db.refresh(course)

    await notify_course_webhook(course, "unpublished")
    return course
