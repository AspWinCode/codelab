"""Модель данных согласно разделу 6 ТЗ. Минимальный набор сущностей и связей;
конкретная схема уточняется на этапе проектирования (см. README)."""
import enum

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Enum as SQLEnum,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import backref, relationship

from app.database import Base


class CourseStatus(str, enum.Enum):
    DRAFT = "draft"
    IN_REVIEW = "in_review"
    PUBLISHED = "published"
    ARCHIVED = "archived"


class EnrollmentStatus(str, enum.Enum):
    PLANNED = "planned"
    ACTIVE = "active"
    SUSPENDED = "suspended"
    COMPLETED = "completed"
    REVOKED = "revoked"


class LearningItemType(str, enum.Enum):
    THEORY = "theory"
    VIDEO = "video"
    FILE = "file"
    LINK = "link"
    QUIZ = "quiz"
    OGE_TASK = "oge_task"
    EGE_TASK = "ege_task"
    TASK = "task"
    MANUAL = "manual"
    CHECKPOINT = "checkpoint"
    # Snap!-задание (блочное программирование, IAM для «Новичок»): слева
    # пошаговая инструкция (см. LearningItem.steps), справа постоянный iframe
    # на snap.tirskix.space — редактор не перезагружается между шагами.
    SNAP_TASK = "snap_task"
    # GDevelop-задание — тот же паттерн, что Snap! (шаги слева, статичный
    # iframe справа), только на gdevelop.tirskix.space. Тоже без автопроверки
    # пока (см. LearningItem.steps, общий для обоих типов).
    GDEVELOP_TASK = "gdevelop_task"
    # Задание "Черепашка" — тот же паттерн (шаги слева, статичный iframe
    # справа), только на turtle.tirskix.space: свой редактор с переключателем
    # блоки/код (Blockly + JS), рисующий на canvas. Тоже без автопроверки.
    TURTLE_TASK = "turtle_task"
    # Проект с ручной проверкой: ученик прикрепляет один или несколько файлов
    # (исходный код и т.п.), тренер их скачивает, комментирует по файлу,
    # принимает/отправляет на доработку и ставит оценку. См. ProjectSubmission.
    PROJECT = "project"
    # Структурные узлы дерева курса — организационная иерархия без
    # собственного контента, ровно 4 уровня (см. app/services/tree_rules.py):
    # модуль → подмодуль → тема → подтема. Контентные типы выше могут лежать
    # на любом из этих уровней.
    MODULE = "module"
    SUBMODULE = "submodule"
    TOPIC = "topic"
    SUBTOPIC = "subtopic"


# Статусы посылки — JDG-001, JDG-004.
class SubmissionStatus(str, enum.Enum):
    CREATED = "created"
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    CANCELLED = "cancelled"
    SYSTEM_ERROR = "system_error"


class Verdict(str, enum.Enum):
    ACCEPTED = "Accepted"
    WRONG_ANSWER = "Wrong Answer"
    TIME_LIMIT_EXCEEDED = "Time Limit Exceeded"
    MEMORY_LIMIT_EXCEEDED = "Memory Limit Exceeded"
    RUNTIME_ERROR = "Runtime Error"
    COMPILATION_ERROR = "Compilation Error"
    PRESENTATION_ERROR = "Presentation Error"
    SECURITY_VIOLATION = "Security Violation"
    INTERNAL_ERROR = "Internal Error"


class User(Base):
    """IAM-002: локальная учётка создаётся по доверенным атрибутам SSO при первом входе."""

    __tablename__ = "users"

    id = Column(Integer, primary_key=True)
    # "lp-student-{id}" от портала — стабильный ключ вместо имени/email (INT-004).
    external_ref = Column(String(128), unique=True, nullable=False, index=True)
    full_name = Column(String(255), nullable=False)
    role = Column(String(32), nullable=False, default="student")
    # IAM-003: группы/направления, переданные порталом при SSO.
    groups = Column(JSON, nullable=False, default=list)
    directions = Column(JSON, nullable=False, default=list)
    is_blocked = Column(Boolean, nullable=False, default=False)
    # Куда вести кнопку "Назад в кабинет" (LMS Student Portal) — приходит в
    # подписанном SSO-токене портала (claim "return_to", см. kodex_sso.py в
    # learning-portal-main) и обновляется при каждом SSO-входе, чтобы
    # оставаться валидным даже после истечения текущей сессии Codelab
    # (ссылка не требует активной аутентификации, это обычная навигация).
    return_to_url = Column(String(512), nullable=True)
    # IAM-004: "завершить активные сессии" — раз сессия это подписанный JWT без
    # состояния на сервере, отозвать конкретный токен нельзя; вместо этого
    # любой токен, выданный ДО этой отметки, считается недействительным
    # (проверка в app/deps.py по iat).
    sessions_invalidated_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    last_login_at = Column(DateTime(timezone=True), nullable=True)

    enrollments = relationship("Enrollment", back_populates="user")
    drafts = relationship("Draft", back_populates="user")
    submissions = relationship("Submission", back_populates="user")


class LoginEvent(Base):
    """IAM-004: история входов — администратор должен её просматривать."""

    __tablename__ = "login_events"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")


class Course(Base):
    __tablename__ = "courses"

    id = Column(Integer, primary_key=True)
    slug = Column(String(128), unique=True, nullable=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    status = Column(SQLEnum(CourseStatus), nullable=False, default=CourseStatus.DRAFT)
    # Отдельно от status: "архивный" — просто скрыт из основного списка студии
    # методиста, не про публикацию (тот же смысл, что LearningItem.is_archived).
    # status тем временем остаётся про publish/unpublish жизненный цикл курса.
    is_archived = Column(Boolean, nullable=False, default=False)
    created_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    versions = relationship(
        "CourseVersion",
        back_populates="course",
        order_by="CourseVersion.version_number",
        foreign_keys="CourseVersion.course_id",
    )
    # Публикация создаёт отдельную версию (LMS-006); это — активная опубликованная.
    # use_alter=True: без этого Alembic/Postgres не могут создать courses и
    # course_versions — у них взаимные внешние ключи (course_versions.course_id
    # наоборот ссылается на courses.id), см. commit-сообщение.
    active_version_id = Column(
        Integer,
        ForeignKey("course_versions.id", use_alter=True, name="fk_courses_active_version"),
        nullable=True,
    )


class CourseVersion(Base):
    """LMS-006: изменение черновика не меняет уже опубликованную версию."""

    __tablename__ = "course_versions"

    id = Column(Integer, primary_key=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    version_number = Column(Integer, nullable=False)
    published_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    course = relationship("Course", back_populates="versions", foreign_keys=[course_id])
    items = relationship("LearningItem", back_populates="course_version", order_by="LearningItem.position")

    __table_args__ = (UniqueConstraint("course_id", "version_number", name="uq_course_version"),)


class LearningItem(Base):
    __tablename__ = "learning_items"

    id = Column(Integer, primary_key=True)
    course_version_id = Column(Integer, ForeignKey("course_versions.id"), nullable=False, index=True)
    parent_id = Column(Integer, ForeignKey("learning_items.id"), nullable=True)
    # Айтем предыдущей версии, из которого сделан этот клон при публикации
    # (publish_course) — связывает один и тот же логический элемент между
    # версиями курса, т.к. при каждой публикации айтемы клонируются с новыми
    # id. Используется, чтобы переносить ProjectSubmission/ItemCompletion/
    # Enrollment.last_item_id на новый активный айтем вместо того, чтобы они
    # "терялись", указывая на уже неактивную версию.
    source_item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=True)
    type = Column(SQLEnum(LearningItemType), nullable=False)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    # EDT-001: содержимое теории/материала — Markdown с изображениями/видео/кодом/формулами,
    # рендерится на фронтенде (раздел 5.3). Автосохранение — EDT-006, PUT .../items/{id}.
    content = Column(Text, nullable=True)
    is_required = Column(Boolean, nullable=False, default=True)
    weight = Column(Float, nullable=False, default=1.0)
    position = Column(Integer, nullable=False, default=0)
    # Условия открытия — например {"after_item_id": 12, "min_score": 60} (LMS-004).
    unlock_rules = Column(JSON, nullable=False, default=dict)
    problem_revision_id = Column(Integer, ForeignKey("problem_revisions.id"), nullable=True)
    # Срок сдачи для type=project — используется для бейджа "просрочено" у
    # ученика и в списке сдач тренера; для остальных типов не заполняется.
    due_at = Column(DateTime(timezone=True), nullable=True)
    # Для type=project: если задан — справа показывается тот же статичный
    # iframe-редактор, что у snap_task/gdevelop_task/turtle_task (сейчас
    # единственное значение — "turtle"), а не форма ручной загрузки файла.
    # Проверка остаётся ручной (ProjectSubmission) — редактор только отправляет
    # код родителю через postMessage, который сам прикрепляет его файлом и
    # отправляет на проверку. См. frontend CoursePage.tsx::ProjectView.
    embed_editor = Column(String(32), nullable=True)
    # Шаги для type=snap_task/gdevelop_task/turtle_task: [{"title": str,
    # "content": html}, ...]. Панель редактора в них не участвует — она одна
    # и статична на весь элемент, шаги листают только текст инструкции слева.
    steps = Column(JSON, nullable=True)
    # Вопросы для type=quiz: [{"text": str, "options": [{"text": str, "correct": bool}]}, ...].
    # Один тип вопроса — несколько правильных ответов (checkbox). Живут прямо
    # на элементе, не в отдельном банке — переиспользование между тестами не
    # нужно (решение владельца продукта 2026-09-23).
    quiz_questions = Column(JSON, nullable=True)
    oge_answer = Column(JSON, nullable=True)
    # Только для type=oge_task — лимит попыток и что показывать ученику
    # после отправки (ТЗ п.16.9, Этап 3). null в oge_max_attempts = не
    # ограничено, как max_attempts у ProblemRevision (GRD-001).
    oge_max_attempts = Column(Integer, nullable=True)
    oge_allow_retry_after_success = Column(Boolean, nullable=False, default=True)
    oge_show_result_immediately = Column(Boolean, nullable=False, default=True)
    oge_show_correct_answer = Column(Boolean, nullable=False, default=False)
    # Архивация каскадится на все дочерние узлы в момент действия (см.
    # app/services/tree_rules.py: set_item_archived) — простой флаг, не
    # "скрыт, если у предка is_archived", чтобы не пересчитывать видимость
    # по всей цепочке предков на каждый рендер дерева.
    is_archived = Column(Boolean, nullable=False, default=False)

    course_version = relationship("CourseVersion", back_populates="items")
    # remote_side идёт на backref ("parent"), не на "children" — иначе
    # relationship переворачивается: "children" становится скаляром (None),
    # а "parent" — коллекцией. foreign_keys обязателен — на learning_items
    # теперь два self-referential FK (parent_id и source_item_id), без него
    # SQLAlchemy не может понять, по какому из них строить children/parent.
    children = relationship(
        "LearningItem",
        backref=backref("parent", remote_side="LearningItem.id"),
        foreign_keys="LearningItem.parent_id",
    )
    problem_revision = relationship("ProblemRevision")


class ProblemRevision(Base):
    """Минимальные поля — Приложение Б ТЗ."""

    __tablename__ = "problem_revisions"

    id = Column(Integer, primary_key=True)
    # Стабильный id задачи через ревизии (TASK-006).
    task_id = Column(Integer, nullable=False, index=True)
    revision_number = Column(Integer, nullable=False, default=1)
    title = Column(String(255), nullable=False)
    statement = Column(Text, nullable=False, default="")
    input_format = Column(Text, nullable=True)
    output_format = Column(Text, nullable=True)
    constraints = Column(Text, nullable=True)
    examples = Column(JSON, nullable=False, default=list)  # [{"input": "...", "output": "..."}]
    template_code = Column(Text, nullable=True)
    reference_solution = Column(Text, nullable=True)
    language = Column(String(32), nullable=False, default="python3")  # id из app/services/environments.py (ADM-001/002/003)
    # ADM-003: схема+seed для окружения sql-sqlite — CREATE TABLE/INSERT,
    # исполняется доверенным кодом методиста (не решением ученика) при сборке
    # свежей базы перед каждым прогоном, см. app/services/runner.py.
    sql_fixture = Column(Text, nullable=True)
    time_limit_ms = Column(Integer, nullable=False, default=2000)
    memory_limit_mb = Column(Integer, nullable=False, default=256)
    allowed_libraries = Column(JSON, nullable=False, default=list)
    # [{"input": "...", "expected": "...", "is_hidden": bool, "group": "default", "weight": 1.0}]
    tests = Column(JSON, nullable=False, default=list)
    checker = Column(String(32), nullable=False, default="exact")  # exact | trimmed | numeric | custom
    max_attempts = Column(Integer, nullable=True)  # null = не ограничено (GRD-001)
    scoring_policy = Column(String(16), nullable=False, default="best")  # best | last | first_accepted
    hints = Column(JSON, nullable=False, default=list)
    explanation = Column(Text, nullable=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class Enrollment(Base):
    __tablename__ = "enrollments"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    course_version_id = Column(Integer, ForeignKey("course_versions.id"), nullable=True)
    status = Column(SQLEnum(EnrollmentStatus), nullable=False, default=EnrollmentStatus.ACTIVE)
    source = Column(String(32), nullable=False, default="lms")  # lms | manual
    starts_at = Column(DateTime(timezone=True), nullable=True)
    ends_at = Column(DateTime(timezone=True), nullable=True)
    # STU-005: последняя открытая позиция в материале — "продолжить обучение".
    last_item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=True)
    # NTF-001: чтобы не слать напоминание о дедлайне повторно на каждый прогон
    # проверки (см. app/notify_deadlines.py).
    deadline_notified_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="enrollments")
    course = relationship("Course")

    __table_args__ = (UniqueConstraint("user_id", "course_id", name="uq_user_course_enrollment"),)


class ItemCompletion(Base):
    """Факт прохождения учеником контентного элемента курса.

    Задачи и тесты получают completed из своих результатов, а теория,
    видео и другие материалы не имеют посылки/попытки, поэтому их статус
    хранится отдельно.
    """

    __tablename__ = "item_completions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=False, index=True)
    completed_at = Column(DateTime(timezone=True), server_default=func.now())
    # Отдельный прогресс по шагам Snap/GDevelop/Черепашки. Индексы совпадают
    # с LearningItem.steps и не влияют на общий факт завершения элемента.
    step_checks = Column(JSON, nullable=False, default=list)

    user = relationship("User")
    item = relationship("LearningItem")

    __table_args__ = (UniqueConstraint("user_id", "item_id", name="uq_user_item_completion"),)


class Draft(Base):
    """IDE-002: последний сохранённый код ученика по задаче."""

    __tablename__ = "drafts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    problem_revision_id = Column(Integer, ForeignKey("problem_revisions.id"), nullable=False, index=True)
    code = Column(Text, nullable=False, default="")
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())

    user = relationship("User", back_populates="drafts")

    __table_args__ = (UniqueConstraint("user_id", "problem_revision_id", name="uq_user_problem_draft"),)


class Submission(Base):
    """Неизменяемая посылка (IDE-004) — ссылается на точную ревизию задачи."""

    __tablename__ = "submissions"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    problem_revision_id = Column(Integer, ForeignKey("problem_revisions.id"), nullable=False, index=True)
    code = Column(Text, nullable=False)
    language = Column(String(32), nullable=False, default="python3")
    status = Column(SQLEnum(SubmissionStatus), nullable=False, default=SubmissionStatus.CREATED)
    # JDG-012: приоритет в очереди — выше забирается раньше (например, ручной
    # перезапуск после починки Checker'а получает приоритет выше обычных посылок).
    priority = Column(Integer, nullable=False, default=0)
    verdict = Column(SQLEnum(Verdict), nullable=True)
    score = Column(Float, nullable=True)
    stdout = Column(Text, nullable=True)
    stderr = Column(Text, nullable=True)
    # Вывод, который реально дал код ученика, и вывод, который требовался —
    # оба с ОДНОГО И ТОГО ЖЕ первого несовпавшего теста (а не последнего
    # прогнанного — judge.py продолжает все тесты ради частичного балла,
    # так что stdout/stderr выше могут быть уже от другого, более позднего
    # теста). Пусто при ACCEPTED. См. запрос методиста 14.10.2026 — ученику
    # показываем результат сравнения, а не эталонный код решения.
    actual_output = Column(Text, nullable=True)
    expected_output = Column(Text, nullable=True)
    # Готовое объяснение на русском по типу исключения (EOFError, IndexError
    # и т.п.) из stderr — без ИИ, по словарю в app/services/error_explain.py;
    # дополняет трассировку в интерфейсе, не заменяет её.
    error_explanation = Column(Text, nullable=True)
    manual_score_override = Column(Float, nullable=True)  # GRD-004: хранится отдельно от авто-результата
    manual_comment = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User", back_populates="submissions")
    problem_revision = relationship("ProblemRevision")


class QuizAttempt(Base):
    """Попытка прохождения теста (type=quiz) — счёт (0..100, доля верно
    отвеченных вопросов) считается сразу и синхронно (не через очередь
    воркера, как у задач — сравнение вариантов ответа не требует песочницы)."""

    __tablename__ = "quiz_attempts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=False, index=True)
    # [[индексы выбранных вариантов по вопросу 0], [по вопросу 1], ...] —
    # порядок соответствует item.quiz_questions на момент попытки.
    answers = Column(JSON, nullable=False)
    score = Column(Float, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class InteractiveProgress(Base):
    """Versioned learner practice, separate from official grades and completions."""

    __tablename__ = "interactive_progress"
    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("learning_items.id", ondelete="CASCADE"), nullable=False, index=True)
    course_version_id = Column(Integer, ForeignKey("course_versions.id", ondelete="CASCADE"), nullable=False)
    revision = Column(String(64), nullable=False)
    generation = Column(Integer, nullable=False)
    state = Column(JSON, nullable=False)
    updated_at = Column(DateTime(timezone=True), nullable=False, server_default=func.now())
    __table_args__ = (UniqueConstraint("user_id", "item_id", "revision", name="uq_interactive_progress_revision"),)


class OgeAttempt(Base):
    __tablename__ = "oge_attempts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=False, index=True)
    answer = Column(String(255), nullable=False)
    score = Column(Float, nullable=False, default=0)
    # Необязательный файл (например, фото решения на бумаге) — только в
    # дополнение к числовому ответу, который проверяется автоматически;
    # сам файл ни на что не влияет и не проверяется. Хранилище общее с
    # ProjectFile (services/project_files.py) — тот же приватный каталог.
    file_stored_name = Column(String(64), nullable=True)
    file_original_filename = Column(String(255), nullable=True)
    file_content_type = Column(String(128), nullable=True)
    file_size = Column(Integer, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")
    item = relationship("LearningItem")


class EgeAttempt(Base):
    """Проверяемая попытка ученика для задания типа ege_task."""

    __tablename__ = "ege_attempts"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=False, index=True)
    answer = Column(String(255), nullable=False)
    score = Column(Float, nullable=False, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")
    item = relationship("LearningItem")


class Progress(Base):
    __tablename__ = "progress"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    course_id = Column(Integer, ForeignKey("courses.id"), nullable=False, index=True)
    completed_items = Column(Integer, nullable=False, default=0)
    total_items = Column(Integer, nullable=False, default=0)
    percent = Column(Float, nullable=False, default=0.0)
    points = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now(), server_default=func.now())

    user = relationship("User")
    course = relationship("Course")

    __table_args__ = (UniqueConstraint("user_id", "course_id", name="uq_user_course_progress"),)


class AuditEvent(Base):
    """RBAC-003, OBS-005: журналирование смены ролей, публикаций, ручных правок и т.д."""

    __tablename__ = "audit_events"

    id = Column(Integer, primary_key=True)
    actor_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    action = Column(String(64), nullable=False)
    object_type = Column(String(64), nullable=False)
    object_id = Column(Integer, nullable=True)
    result = Column(String(16), nullable=False, default="ok")
    meta = Column(JSON, nullable=False, default=dict)
    created_at = Column(DateTime(timezone=True), server_default=func.now())


class NotificationType(str, enum.Enum):
    """NTF-001: назначение курса и результат ручной проверки — обязательные
    (нельзя отключить, NTF-003); приближение дедлайна — необязательное."""

    COURSE_ASSIGNED = "course_assigned"
    DEADLINE_APPROACHING = "deadline_approaching"
    MANUAL_REVIEW_RESULT = "manual_review_result"
    # Результат ревью проекта (принят/на доработку) — как MANUAL_REVIEW_RESULT,
    # обязательное: ученик должен узнать вердикт по своей сдаче.
    PROJECT_REVIEWED = "project_reviewed"
    # Ручное напоминание тренера "не забудь сдать"/"просрочено" — необязательное,
    # как DEADLINE_APPROACHING.
    PROJECT_REMINDER = "project_reminder"


MANDATORY_NOTIFICATION_TYPES = {
    NotificationType.COURSE_ASSIGNED,
    NotificationType.MANUAL_REVIEW_RESULT,
    NotificationType.PROJECT_REVIEWED,
}


class Notification(Base):
    """NTF-001: внутренние уведомления. Email/push/мессенджеры (NTF-002) как
    каналы доставки не реализованы — см. README."""

    __tablename__ = "notifications"

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    type = Column(SQLEnum(NotificationType), nullable=False)
    title = Column(String(255), nullable=False)
    body = Column(Text, nullable=True)
    is_read = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    user = relationship("User")


class NotificationPreference(Base):
    """NTF-003: пользователь управляет только необязательными типами —
    обязательные (MANDATORY_NOTIFICATION_TYPES) игнорируют этот флаг."""

    __tablename__ = "notification_preferences"
    __table_args__ = (UniqueConstraint("user_id", "type", name="uq_user_notification_type"),)

    id = Column(Integer, primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    type = Column(SQLEnum(NotificationType), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)

    user = relationship("User")


class ProjectSubmissionStatus(str, enum.Enum):
    DRAFT = "draft"  # ученик прикрепляет файлы, ещё не отправил
    SUBMITTED = "submitted"  # отправлено, ждёт проверки тренера
    NEEDS_REVISION = "needs_revision"  # тренер вернул на доработку
    ACCEPTED = "accepted"  # тренер принял работу


class ProjectSubmission(Base):
    """Сдача проекта (type=project): в отличие от Submission (код на
    авто-проверку по ProblemRevision), тут — набор произвольных файлов на
    ручную проверку тренером. "На доработку" не переиспользует ту же строку —
    заводит новую попытку (attempt_number+1), старая остаётся в истории."""

    __tablename__ = "project_submissions"

    id = Column(Integer, primary_key=True)
    learning_item_id = Column(Integer, ForeignKey("learning_items.id"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    attempt_number = Column(Integer, nullable=False, default=1)
    status = Column(SQLEnum(ProjectSubmissionStatus), nullable=False, default=ProjectSubmissionStatus.DRAFT)
    submitted_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_at = Column(DateTime(timezone=True), nullable=True)
    reviewed_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    score = Column(Float, nullable=True)
    review_comment = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    learning_item = relationship("LearningItem")
    user = relationship("User", foreign_keys=[user_id])
    reviewed_by = relationship("User", foreign_keys=[reviewed_by_id])
    files = relationship("ProjectFile", back_populates="submission", order_by="ProjectFile.uploaded_at")


class ProjectFile(Base):
    __tablename__ = "project_files"

    id = Column(Integer, primary_key=True)
    submission_id = Column(Integer, ForeignKey("project_submissions.id"), nullable=False, index=True)
    original_filename = Column(String(255), nullable=False)
    # Имя на диске — случайное, не то, что прислал ученик (как в
    # services/uploads.py::save_upload, SEC-005/SEC-006).
    stored_name = Column(String(64), nullable=False)
    content_type = Column(String(128), nullable=False)
    size = Column(Integer, nullable=False)
    uploaded_at = Column(DateTime(timezone=True), server_default=func.now())

    submission = relationship("ProjectSubmission", back_populates="files")
    comments = relationship("ProjectFileComment", back_populates="file", order_by="ProjectFileComment.created_at")


class ProjectFileComment(Base):
    __tablename__ = "project_file_comments"

    id = Column(Integer, primary_key=True)
    file_id = Column(Integer, ForeignKey("project_files.id"), nullable=False, index=True)
    author_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    body = Column(Text, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    file = relationship("ProjectFile", back_populates="comments")
    author = relationship("User")
