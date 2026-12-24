"""Bounded, versioned interactive practice. Never modifies official grades.

The lesson definition is the source of correctness; counters and simulation
interactions are learner-reported practice, not evidence of official achievement.
"""
from datetime import datetime, timezone
import hashlib
import json
import re
from typing import Annotated, Literal

from fastapi import HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StringConstraints, ValidationError
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer

from app.models import Course, CourseStatus, CourseVersion, Enrollment, EnrollmentStatus, InteractiveProgress, ItemCompletion, LearningItem, LearningItemType, User
from app.services.course_admin import _legacy_prerequisites
from app.services.progress_calc import is_item_passed, is_item_unlocked

MARKER = "<!-- codelab-interactive:v1 -->"
MAX_BODY_BYTES = 200_000
MAX_QUESTIONS = 490
MAX_COUNTER = 100_000
Id = Annotated[str, StringConstraints(pattern=r"^[a-zA-Z0-9_-]{1,50}$", strict=True)]
ShortText = Annotated[str, StringConstraints(max_length=40, strict=True)]
NumberText = Annotated[str, StringConstraints(pattern=r"^[0-9]{0,3}$", strict=True)]
Index = Annotated[int, Field(strict=True, ge=0, le=19)]
Counter = Annotated[int, Field(strict=True, ge=0, le=MAX_COUNTER)]
Answer = Index | ShortText | Annotated[list[Index | None], Field(max_length=20)] | None


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class StudioState(StrictModel):
    stage: Annotated[int, Field(ge=0, le=4)]
    selected: list[Id] = Field(max_length=2)
    order: list[Id] = Field(min_length=4, max_length=4)
    start: NumberText
    end: NumberText
    cut: bool
    minutes: NumberText
    seconds: NumberText
    total: NumberText
    volume: bool
    output: bool
    partialChecked: bool
    observed: bool


class WorkshopActions(StrictModel):
    trim: Annotated[int, Field(ge=0, le=5)] = 0
    counts: list[Annotated[int, Field(ge=0, le=99)] | None] = Field(default_factory=lambda: [None, None, None], min_length=3, max_length=3)
    totalChecked: bool = False
    rotation: Annotated[int, Field(ge=0, le=3)] = 1
    imageSaved: bool = False
    keyboard: bool = False
    renameTested: bool = False


class FilesWorkshopState(StrictModel):
    kind: Literal["files-workshop-v1"]
    apps: dict[Id, Id] = Field(max_length=4)
    sort: dict[Id, Id] = Field(max_length=6)
    sortChecked: bool
    prediction: Literal["", "rename", "export"]
    firstPrediction: Literal["", "rename", "export"]
    conversion: Literal["original", "renamed", "exported"]
    opened: bool
    exported: bool
    outgoing: list[Id] = Field(max_length=8)
    packageChecked: bool
    actions: WorkshopActions | None = None


class HistoryEntry(StrictModel):
    variant: Annotated[int, Field(ge=0, le=9)]
    score: Annotated[int, Field(ge=0, le=40)]


class PracticeState(StrictModel):
    answers: dict[Id, Answer] = Field(default_factory=dict, max_length=MAX_QUESTIONS)
    attempts: dict[Id, Counter] = Field(default_factory=dict, max_length=90)
    hints: dict[Id, Counter] = Field(default_factory=dict, max_length=90)
    passed: dict[Id, StrictBool] = Field(default_factory=dict, max_length=90)
    checkedAnswers: dict[Id, Answer] = Field(default_factory=dict, max_length=90)
    mistakes: dict[Id, Answer] = Field(default_factory=dict, max_length=90)
    examVariant: Annotated[int, Field(ge=0, le=9)] = 0
    examScore: Annotated[int, Field(ge=0, le=40)] | None = None
    examMiss: list[Annotated[str, StringConstraints(max_length=4000)]] = Field(default_factory=list, max_length=40)
    examFinished: bool = False
    history: list[HistoryEntry] = Field(default_factory=list, max_length=100)
    projectDraft: Annotated[str, StringConstraints(max_length=10000)] = ""
    rubric: list[Index] = Field(default_factory=list, max_length=20)
    studio: StudioState | FilesWorkshopState | None = None
    studioAttempts: dict[Id, Counter] = Field(default_factory=dict, max_length=4)
    studioMistakes: dict[Id, StudioState | FilesWorkshopState] = Field(default_factory=dict, max_length=4)


class ProgressWrite(StrictModel):
    learner_id: Annotated[int, Field(gt=0)]
    revision: Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
    generation: Annotated[int, Field(ge=0, le=2_000_000_000)]
    state: PracticeState


class ProgressResponse(BaseModel):
    learner_id: int
    revision: str
    course_version_id: int
    generation: int
    updated_at: datetime | None
    state: dict | None


def invalid() -> HTTPException:
    # Never echo potentially private pupil text or invalid payload into responses.
    return HTTPException(422, "Недопустимый формат данных интерактивного урока")


def conflict() -> HTTPException:
    return HTTPException(409, "Прогресс или версия урока уже изменились. Обновите урок.")


async def read_write_payload(request: Request) -> ProgressWrite:
    content_length = request.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > MAX_BODY_BYTES:
                raise HTTPException(413, "Слишком большой объём данных практики")
        except ValueError:
            raise invalid()
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_BODY_BYTES:
            raise HTTPException(413, "Слишком большой объём данных практики")
        body.extend(chunk)
    try:
        return ProgressWrite.model_validate_json(body)
    except (ValidationError, ValueError, RecursionError):
        raise invalid()


def revision_of(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _index(value, count):
    return type(value) is int and 0 <= value < count


def _strings(value, limit, max_length=4000):
    return isinstance(value, list) and len(value) <= limit and all(isinstance(v, str) and len(v) <= max_length for v in value)


def _identifier(value):
    return isinstance(value, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,50}", value) is not None


def _options_for_row(question, i):
    return question["optionsByRow"][i] if "optionsByRow" in question else question["options"]


def _answer_shape(question, value, *, complete=False):
    if value is None:
        return not complete
    kind = question["type"]
    if kind == "digits":
        return isinstance(value, str) and len(value) <= 40 and (not complete or bool(value.strip()))
    if kind == "single":
        return _index(value, len(question["options"]))
    if not isinstance(value, list):
        return False
    if kind == "multi":
        return (not complete or bool(value)) and len(value) <= 20 and all(_index(i, len(question["options"])) for i in value) and len(set(value)) == len(value)
    if kind == "match":
        return len(value) == len(question["prompts"]) and all((v is None and not complete) or _index(v, len(_options_for_row(question, i))) for i, v in enumerate(value))
    return False


def _is_correct(question, value):
    if not _answer_shape(question, value, complete=True):
        return False
    correct = question["answer"]
    if question["type"] == "multi":
        return set(value) == set(correct)
    if question["type"] == "digits":
        return value.strip() == correct
    return value == correct


def _question_definition(q):
    if not isinstance(q, dict) or not _identifier(q.get("id")) or not isinstance(q.get("title"), str) or len(q["title"]) > 4000:
        return False
    if not _strings(q.get("hints", []), 5) or any(not isinstance(q.get(k, ""), str) or len(q.get(k, "")) > 4000 for k in ("explain", "topic")):
        return False
    kind = q.get("type")
    if kind not in ("single", "multi", "digits", "match") or "answer" not in q:
        return False
    if kind == "match":
        if not _strings(q.get("prompts"), 20) or not q["prompts"]:
            return False
        rows = q.get("optionsByRow")
        if "optionsByRow" in q:
            if not isinstance(rows, list) or len(rows) != len(q["prompts"]) or not all(_strings(row, 20) and row for row in rows):
                return False
        elif not _strings(q.get("options"), 20) or not q["options"]:
            return False
    elif not _strings(q.get("options"), 20) or len(q["options"]) < 2:
        return False
    if kind == "digits":
        val = q["answer"]
        return isinstance(val, str) and len(q["options"]) <= 9 and re.fullmatch(r"[1-9]{1,9}", val) is not None and val == "".join(sorted(set(val))) and all(int(c) <= len(q["options"]) for c in val)
    return _answer_shape(q, q["answer"], complete=True)


def _simulation_definition(s):
    if isinstance(s, dict) and s.get("kind") == "files-workshop-v1":
        return (set(s) == {"kind", "title", "goal"} or set(s) == {"kind", "title", "goal", "handsOn"} and s.get("handsOn") is True) and all(isinstance(s[k], str) and s[k].strip() and len(s[k]) <= n for k, n in (("title", 400), ("goal", 1000)))
    if not isinstance(s, dict) or set(s) != {"kind", "title", "goal", "devices", "blocks", "duration", "pauseStart", "pauseEnd"} or s["kind"] != "audio-studio-v1":
        return False
    if not all(isinstance(s[k], str) and s[k].strip() and len(s[k]) <= n for k, n in (("title", 400), ("goal", 1000))):
        return False
    devices, blocks = s["devices"], s["blocks"]
    if not isinstance(devices, list) or not 3 <= len(devices) <= 8 or not isinstance(blocks, list) or len(blocks) != 4:
        return False
    for rows, keys, labels in ((devices, {"id", "label", "description", "required"}, ("label", "description")), (blocks, {"id", "action", "tool", "result"}, ("action", "tool", "result"))):
        if not all(isinstance(r, dict) and set(r) == keys and _identifier(r["id"]) and all(isinstance(r[k], str) and r[k].strip() and len(r[k]) <= 400 for k in labels) for r in rows):
            return False
        if len({r["id"] for r in rows}) != len(rows):
            return False
    if not all(type(d["required"]) is bool for d in devices) or sum(d["required"] for d in devices) != 2:
        return False
    return all(type(s[k]) is int for k in ("duration", "pauseStart", "pauseEnd")) and 20 <= s["duration"] <= 300 and 1 <= s["pauseStart"] < s["pauseEnd"] < s["duration"]


def parse_definition(content: str):
    if not content.startswith(MARKER) or len(content) > 8_000_000:
        raise invalid()
    try:
        lesson = json.loads(content[len(MARKER):])
        if not isinstance(lesson, dict) or not all(isinstance(lesson.get(k), str) and len(lesson[k]) <= limit for k, limit in (("title", 4000), ("theory", 7_500_000), ("guided", 100_000), ("projectIntro", 10_000))):
            raise invalid()
        p, j, exams = lesson.get("practice"), lesson.get("project"), lesson.get("exams")
        if not isinstance(p, list) or len(p) > 60 or not isinstance(j, list) or len(j) > 30 or not isinstance(exams, list) or len(exams) > 10 or not all(isinstance(e, list) and 1 <= len(e) <= 40 for e in exams) or not _strings(lesson.get("rubric"), 20):
            raise invalid()
        questions = p + j + [q for e in exams for q in e]
        if not all(_question_definition(q) for q in questions) or len({q["id"] for q in questions}) != len(questions):
            raise invalid()
        if "simulation" in lesson and not _simulation_definition(lesson["simulation"]):
            raise invalid()
        if "simulation" not in lesson and (not p or not exams):
            raise invalid()
        return lesson
    except (TypeError, KeyError, ValueError, RecursionError):
        raise invalid()


_FILES_APPS = {"sound": "audio", "plan": "sheet", "device": "os"}
_FILES_SORT = {"notice": "text", "poster": "image", "intro": "audio", "list": "sheet", "backup": "archive", "video": "video"}
_FILES_SOURCE = {"notice": "notice.docx", "poster": "poster.png", "rehearsal": "rehearsal.wav", "schedule": "schedule.xlsx", "backup": "old_versions.zip", "notes": "notes.txt", "clip": "teaser.mp4", "rehearsal-mp3": "rehearsal.mp3"}
_FILES_REQUIRED = {"notice", "poster", "schedule", "rehearsal-mp3"}
_FILES_APP_LABELS = {"text": "Текстовый редактор", "image": "Редактор изображений", "audio": "Аудиоредактор", "sheet": "Табличный редактор", "os": "Операционная система"}
_FILES_CATEGORY_LABELS = {"text": "Текст", "image": "Изображение", "audio": "Звук", "sheet": "Таблица", "archive": "Архив", "video": "Видео"}
_FILES_APP_TASKS = {"sound": "Убрать лишний звук", "plan": "Таблица выступлений", "device": "Работа устройств и запуск приложений"}
_FILES_SORT_NAMES = {"notice": "festival.final.docx", "poster": "poster.jpg", "intro": "intro.wav", "list": "participants.ods", "backup": "backup.2026.zip", "video": "dance.mp4"}
_FILES_STAGE_LABELS = ("Выбор программ", "Типы файлов", "Переименование и экспорт", "Пакет фестиваля")


def _normalize_files_workshop(state, hands_on=False):
    if state is None:
        return None
    s = dict(state)
    if s.get("kind") != "files-workshop-v1":
        raise invalid()
    if not set(s["apps"]) <= set(_FILES_APPS | ({"poster": "image"} if hands_on else {})) or not set(s["apps"].values()) <= set(_FILES_APP_LABELS):
        raise invalid()
    if not set(s["sort"]) <= set(_FILES_SORT) or not set(s["sort"].values()) <= set(_FILES_CATEGORY_LABELS):
        raise invalid()
    if len(set(s["outgoing"])) != len(s["outgoing"]) or not set(s["outgoing"]) <= set(_FILES_SOURCE) or ("rehearsal-mp3" in s["outgoing"] and not s["exported"]):
        raise invalid()
    if (s["prediction"] and not s["firstPrediction"]) or (s["conversion"] != "original" and not (s["prediction"] and s["firstPrediction"])):
        raise invalid()
    s["sortChecked"] = s["sortChecked"] and s["sort"] == _FILES_SORT
    if hands_on:
        a = s["actions"] or WorkshopActions().model_dump()
        a["totalChecked"] = a["totalChecked"] and a["counts"] == [3, 5, 4]
        a["imageSaved"] = a["imageSaved"] and a["rotation"] == 0
        s["actions"] = a
    else:
        s.pop("actions", None)
    s["opened"] = s["opened"] and s["conversion"] == "exported" and (not hands_on or s["actions"]["renameTested"])
    s["packageChecked"] = s["packageChecked"] and s["exported"] and set(s["outgoing"]) == _FILES_REQUIRED
    return s


def _files_stages(s, hands_on=False):
    if s is None:
        return (False, False, False, False)
    applications = _FILES_APPS | ({"poster": "image"} if hands_on else {})
    a = s.get("actions") or {}
    operations = not hands_on or (a.get("trim") == 3 and a.get("counts") == [3, 5, 4] and a.get("totalChecked") and a.get("rotation") == 0 and a.get("imageSaved") and a.get("keyboard"))
    return (bool(s["apps"] == applications and operations), s["sortChecked"], s["opened"], s["packageChecked"])


def _files_answer(stage, s):
    if not s:
        return None
    if stage == 0:
        result = "; ".join(f"{_FILES_APP_TASKS.get(k, 'Поворот афиши')}: {_FILES_APP_LABELS[v]}" for k, v in s["apps"].items()) or "Нет выбора программ"
        a = s.get("actions")
        if a:
            result += f"; выбранный участок звука: {a['trim']}; таблица: {a['counts']}; итог проверен: {'да' if a['totalChecked'] else 'нет'}; поворот: {90*a['rotation']}°; афиша сохранена: {'да' if a['imageSaved'] else 'нет'}; клавиатура: {'да' if a['keyboard'] else 'нет'}"
        return result
    if stage == 1:
        return "; ".join(f"{_FILES_SORT_NAMES[k]}: {_FILES_CATEGORY_LABELS[v]}" for k, v in s["sort"].items()) or "Нет распределения"
    if stage == 2:
        labels = {"": "нет", "rename": "Переименование", "export": "Экспорт"}
        fmt = {"original": "Исходный WAV", "renamed": "WAV (имя MP3)", "exported": "MP3"}
        return f"Первое предсказание: {labels[s['firstPrediction']]}; текущее: {labels[s['prediction']]}; файл: {fmt[s['conversion']]}; открыт: {'да' if s['opened'] else 'нет'}" + (f"; переименование проверено: {'да' if s['actions']['renameTested'] else 'нет'}" if s.get("actions") else "")
    return "; ".join(_FILES_SOURCE[f] for f in s["outgoing"]) or "Пакет пуст"


def _normalize_studio(studio, definition):
    if definition["kind"] == "files-workshop-v1":
        return _normalize_files_workshop(studio, definition.get("handsOn") is True)
    if studio is not None and studio.get("kind") == "files-workshop-v1":
        raise invalid()

    if studio is None:
        return None
    s = dict(studio)
    if len(set(s["selected"])) != len(s["selected"]) or not set(s["selected"]) <= {d["id"] for d in definition["devices"]} or len(set(s["order"])) != 4 or set(s["order"]) != {b["id"] for b in definition["blocks"]}:
        raise invalid()
    num = lambda x: int(x) if x else -1
    chosen = set(s["selected"]) == {d["id"] for d in definition["devices"] if d["required"]}
    ordered = s["order"] == [b["id"] for b in definition["blocks"]]
    s["cut"] = s["cut"] and num(s["start"]) == definition["pauseStart"] and num(s["end"]) == definition["pauseEnd"]
    remaining = definition["duration"] - (definition["pauseEnd"] - definition["pauseStart"])
    math_ok = num(s["minutes"]) == remaining // 60 and num(s["seconds"]) == remaining % 60 and num(s["total"]) == definition["duration"]
    s["observed"] = s["observed"] and s["partialChecked"] and s["volume"] and s["output"]
    possible = 0 if not chosen else 1 if not ordered else 2 if not (s["cut"] and math_ok) else 3 if not s["observed"] else 4
    s["stage"] = min(possible, s["stage"])
    return s


def normalize_state(lesson, payload: PracticeState):
    """Validate state against the lesson and derive current correctness server-side."""
    s = payload.model_dump()
    practice = {q["id"]: q for q in lesson["practice"] + lesson["project"]}
    all_questions = {**practice, **{q["id"]: q for e in lesson["exams"] for q in e}}
    if not set(s["answers"]) <= set(all_questions) or not all(_answer_shape(all_questions[k], v) for k, v in s["answers"].items()):
        raise invalid()
    for key in ("attempts", "hints", "passed", "checkedAnswers", "mistakes"):
        if not set(s[key]) <= set(practice):
            raise invalid()
    if any(n > len(practice[k].get("hints", [])) for k, n in s["hints"].items()):
        raise invalid()
    # Import the explicit checks from old browser-only progress if a correct local
    # answer had been checked. The counters and action history remain self-reported.
    for k, good in s["passed"].items():
        if good and k not in s["checkedAnswers"] and s["attempts"].get(k, 0) > 0 and _is_correct(practice[k], s["answers"].get(k)):
            s["checkedAnswers"][k] = s["answers"][k]
    for key in ("checkedAnswers", "mistakes"):
        if any(s["attempts"].get(k, 0) <= 0 or not _answer_shape(practice[k], v, complete=True) for k, v in s[key].items()):
            raise invalid()
    if any(_is_correct(practice[k], v) for k, v in s["mistakes"].items()):
        raise invalid()
    for k, v in s["checkedAnswers"].items():
        if not _is_correct(practice[k], v):
            s["mistakes"][k] = v
    s["passed"] = {k: _is_correct(practice[k], s["answers"].get(k)) and s["checkedAnswers"].get(k) == s["answers"].get(k) for k in set(s["passed"]) | set(s["checkedAnswers"])}
    if len(set(s["rubric"])) != len(s["rubric"]) or any(i >= len(lesson["rubric"]) for i in s["rubric"]):
        raise invalid()
    exams = lesson["exams"]
    if s["examVariant"] >= max(1, len(exams)) or any(h["variant"] >= len(exams) or h["score"] > len(exams[h["variant"]]) for h in s["history"]):
        raise invalid()
    exam = exams[s["examVariant"]] if exams else []
    if s["examFinished"] and (not exam or any(not _answer_shape(q, s["answers"].get(q["id"]), complete=True) for q in exam)):
        raise invalid()
    if s["examFinished"]:
        missed = [q for q in exam if not _is_correct(q, s["answers"].get(q["id"]))]
        s["examScore"] = len(exam) - len(missed)
        s["examMiss"] = [q.get("topic") or "Повтори тему" for q in missed]
    else:
        s["examScore"] = None
        s["examMiss"] = []
    studio = lesson.get("simulation")
    if studio is None:
        if s["studio"] is not None or s["studioAttempts"] or s["studioMistakes"]:
            raise invalid()
    else:
        if not set(s["studioAttempts"]) <= {"0", "1", "2", "3"} or not set(s["studioMistakes"]) <= {"0", "1", "2", "3"}:
            raise invalid()
        if any(s["studioAttempts"].get(k, 0) <= 0 for k in s["studioMistakes"]):
            raise invalid()
        s["studio"] = _normalize_studio(s["studio"], studio)
        s["studioMistakes"] = {k: _normalize_studio(v, studio) for k, v in s["studioMistakes"].items()}
    if len(json.dumps(s, ensure_ascii=False).encode()) > MAX_BODY_BYTES:
        raise HTTPException(413, "Слишком большой объём данных практики")
    return s


def authorize_active_learner_item(db: Session, user: User, item_id: int, kind: LearningItemType, *, write=False):
    # The authenticated user, not a request ID, establishes ownership.
    if user.role != "student":
        raise HTTPException(403, "Только ученик может выполнять задания")
    item = db.get(LearningItem, item_id)
    version = db.get(CourseVersion, item.course_version_id) if item else None
    if not item or not version or item.type != kind or item.is_archived:
        raise HTTPException(404, "Учебный материал недоступен")
    course_q = db.query(Course).filter_by(id=version.course_id)
    course = (course_q.with_for_update(read=True) if write else course_q).populate_existing().first()
    if not course or course.status != CourseStatus.PUBLISHED or course.is_archived or course.active_version_id != version.id or version.published_at is None:
        raise HTTPException(404, "Учебный материал недоступен")
    enrollment_q = db.query(Enrollment).filter_by(user_id=user.id, course_id=course.id, course_version_id=version.id, status=EnrollmentStatus.ACTIVE)
    enrollment = (enrollment_q.with_for_update() if write else enrollment_q).populate_existing().first()
    if not enrollment:
        raise HTTPException(404, "Учебный материал недоступен")
    # Only lean columns for the remaining items; large authored HTML is not
    # fetched again when traversing the visible/prerequisite tree.
    items = db.query(LearningItem).options(defer(LearningItem.content)).filter_by(course_version_id=version.id).all()
    by_id = {i.id: i for i in items}
    legacy = _legacy_prerequisites(db, items)
    by_id.update({old: by_id[new] for old, new in legacy.items() if new in by_id})
    seen = set()
    node = item
    while node:
        if node.id in seen or node.is_archived:
            raise HTTPException(404, "Учебный материал недоступен")
        seen.add(node.id)
        prerequisite = (node.unlock_rules or {}).get("after_item_id")
        if prerequisite in legacy:
            # Existing helper accepts current item IDs. Check the mapped actual
            # predecessor without mutating unlock rules on the ORM object.
            pred = by_id.get(prerequisite)
            unlocked = bool(pred and (db.query(ItemCompletion.id).filter_by(user_id=user.id, item_id=pred.id).first() or is_item_passed(db, user.id, pred)))
        else:
            unlocked = is_item_unlocked(db, user.id, node, by_id)
        if not unlocked:
            raise HTTPException(404, "Учебный материал недоступен")
        if node.parent_id and node.parent_id not in by_id:
            raise HTTPException(404, "Учебный материал недоступен")
        node = by_id.get(node.parent_id)
    return item


def _authorized_item(db, user, item_id, *, write=False):
    item = authorize_active_learner_item(db, user, item_id, LearningItemType.THEORY, write=write)
    if not (item.content or "").startswith(MARKER):
        raise HTTPException(404, "Интерактивный урок недоступен")
    return item, parse_definition(item.content)


def _current_row(db, user_id, item, revision):
    return db.query(InteractiveProgress).filter_by(user_id=user_id, item_id=item.id, course_version_id=item.course_version_id, revision=revision).first()


def _inherited_row(db, user_id, item, revision):
    """Read exact unchanged clone history without writing into a new version."""
    course_version = db.get(CourseVersion, item.course_version_id)
    if not course_version or not item.source_item_id:
        return None
    # New learners have no inherited record. Avoid fetching potentially 6 MB of
    # authored content for every historical ancestor on each empty report/GET.
    candidates = db.query(InteractiveProgress.id).join(CourseVersion, CourseVersion.id == InteractiveProgress.course_version_id).filter(
        CourseVersion.course_id == course_version.course_id, InteractiveProgress.user_id == user_id,
        InteractiveProgress.revision == revision,
    ).first()
    if candidates is None:
        return None
    seen = {item.id}
    ancestor_id = item.source_item_id
    for _ in range(32):
        if not ancestor_id or ancestor_id in seen:
            break
        seen.add(ancestor_id)
        ancestor = db.get(LearningItem, ancestor_id)
        version = db.get(CourseVersion, ancestor.course_version_id) if ancestor else None
        if not ancestor or not version or version.course_id != course_version.course_id or version.published_at is None or ancestor.type != LearningItemType.THEORY or not ancestor.content or revision_of(ancestor.content) != revision:
            break
        progress = _current_row(db, user_id, ancestor, revision)
        if progress:
            return progress
        ancestor_id = ancestor.source_item_id
    return None


def _response(user_id, item, revision, current, inherited=None):
    record = current or inherited
    updated = record.updated_at if record else None
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return ProgressResponse(learner_id=user_id, revision=revision, course_version_id=item.course_version_id,
                            generation=current.generation if current else 0, updated_at=updated, state=record.state if record else None)


def get_progress(db: Session, user: User, item_id: int):
    item, _ = _authorized_item(db, user, item_id)
    revision = revision_of(item.content)
    current = _current_row(db, user.id, item, revision)
    return _response(user.id, item, revision, current, None if current else _inherited_row(db, user.id, item, revision))


def save_progress(db: Session, user: User, item_id: int, payload: ProgressWrite):
    if payload.learner_id != user.id:
        raise conflict()
    item, lesson = _authorized_item(db, user, item_id, write=True)
    revision = revision_of(item.content)
    if payload.revision != revision or payload.generation >= 2_000_000_000:
        raise conflict()
    state = normalize_state(lesson, payload.state)
    when = datetime.now(timezone.utc)
    if payload.generation == 0:
        try:
            record = InteractiveProgress(user_id=user.id, item_id=item.id, course_version_id=item.course_version_id, revision=revision, generation=1, state=state, updated_at=when)
            db.add(record)
            db.flush()
        except IntegrityError:
            db.rollback()
            raise conflict()
    else:
        changed = db.query(InteractiveProgress).filter_by(user_id=user.id, item_id=item.id, course_version_id=item.course_version_id, revision=revision, generation=payload.generation).update({"generation": payload.generation + 1, "updated_at": when, "state": state}, synchronize_session=False)
        if changed != 1:
            db.rollback()
            raise conflict()
    result = ProgressResponse(learner_id=user.id, revision=revision, course_version_id=item.course_version_id, generation=payload.generation + 1, updated_at=when, state=state)
    db.commit()
    # Return exactly the accepted write, not a later racing update.
    return result


def _answer_display(question, value):
    if value is None:
        return None
    kind = question["type"]
    if kind == "digits":
        return value
    if kind == "single":
        return question["options"][value]
    if kind == "multi":
        return "; ".join(question["options"][i] for i in value)
    if kind == "match":
        return "; ".join(f"{prompt}: {_options_for_row(question, i)[value[i]] if value[i] is not None else 'нет ответа'}" for i, prompt in enumerate(question["prompts"]))
    return None


_STAGE_LABELS = ("Подключение устройств", "Путь звука", "Монтаж записи", "Поиск неисправности")


def _studio_answer(definition, stage, s):
    if not s:
        return None
    if stage == 0:
        return "; ".join(d["label"] for d in definition["devices"] if d["id"] in s["selected"]) or "Нет подключённых устройств"
    if stage == 1:
        labels = {b["id"]: b["action"] for b in definition["blocks"]}
        return " → ".join(labels[b] for b in s["order"])
    if stage == 2:
        return f"Границы паузы: {s['start'] or '—'}–{s['end'] or '—'} с; новая длительность: {s['minutes'] or '—'} мин {s['seconds'] or '—'} с; проверка: {s['total'] or '—'} с"
    yes_no = lambda v: 'да' if v else 'нет'
    return f"Громкость включена: {yes_no(s['volume'])}; правильное устройство вывода: {yes_no(s['output'])}; отдельно проверена причина: {yes_no(s['partialChecked'])}; звук подтверждён: {yes_no(s['observed'])}"


def summarize_interactive_progress(db: Session, user_id: int, item: LearningItem):
    """Trainer DTO. Caller scopes student and published course; no official score."""
    if item.type != LearningItemType.THEORY or item.is_archived or not (item.content or "").startswith(MARKER):
        return None
    revision = revision_of(item.content)
    record = _current_row(db, user_id, item, revision) or _inherited_row(db, user_id, item, revision)
    if not record:
        return None
    try:
        lesson = parse_definition(item.content)
        s = normalize_state(lesson, PracticeState.model_validate(record.state))
    except (HTTPException, ValidationError):
        # Broken/obsolete author definition or payload must not break the rest of
        # the course report. Do not invent completion from unrecognized state.
        return None
    questions = []
    for q in lesson["practice"] + lesson["project"]:
        key = q["id"]
        checked = s["checkedAnswers"].get(key)
        questions.append({"id": key, "title": q["title"], "answer": _answer_display(q, s["answers"].get(key)),
                          "last_error_answer": _answer_display(q, s["mistakes"].get(key)),
                          "last_checked_answer": _answer_display(q, checked),
                          "attempts": s["attempts"].get(key, 0), "hints_used": s["hints"].get(key, 0),
                          "is_correct": _is_correct(q, checked) if checked is not None else None})
    studio = lesson.get("simulation")
    stages = []
    if studio and studio["kind"] == "files-workshop-v1":
        completed = _files_stages(s["studio"], studio.get("handsOn") is True)
        for i, label in enumerate(_FILES_STAGE_LABELS):
            stages.append({"label": label, "completed": completed[i], "attempts": s["studioAttempts"].get(str(i), 0),
                           "answer": _files_answer(i, s["studio"]), "last_error_answer": _files_answer(i, s["studioMistakes"].get(str(i)))})
    else:
        for i, label in enumerate(_STAGE_LABELS if studio else ()):
            stages.append({"label": label, "completed": bool(s["studio"] and s["studio"]["stage"] > i),
                           "attempts": s["studioAttempts"].get(str(i), 0), "answer": _studio_answer(studio, i, s["studio"]),
                           "last_error_answer": _studio_answer(studio, i, s["studioMistakes"].get(str(i)))})
    exam_total = len(lesson["exams"][s["examVariant"]]) if lesson["exams"] else 0
    updated = record.updated_at
    if updated is not None and updated.tzinfo is None:
        updated = updated.replace(tzinfo=timezone.utc)
    return {"updated_at": updated.isoformat() if updated else None, "revision": revision,
            "practice_total": len(lesson["practice"]), "practice_passed": sum(bool(s["passed"].get(q["id"])) for q in lesson["practice"]),
            "project_total": len(lesson["project"]), "project_passed": sum(bool(s["passed"].get(q["id"])) for q in lesson["project"]),
            "stage_total": len(stages), "stages_completed": sum(x["completed"] for x in stages), "stages": stages,
            "questions": questions, "explanation": s["projectDraft"], "rubric_selected": [lesson["rubric"][i] for i in s["rubric"]],
            "exam_score": s["examScore"], "exam_total": exam_total, "official": False}

def require_enhanced_workshop_completion(db: Session, user_id: int, item: LearningItem):
    if item.type != LearningItemType.THEORY or not (item.content or "").startswith(MARKER):
        return
    try:
        lesson = parse_definition(item.content)
    except HTTPException:
        return  # do not change completion of legacy, malformed materials
    sim = lesson.get("simulation") or {}
    if sim.get("kind") != "files-workshop-v1" or sim.get("handsOn") is not True:
        return
    report = summarize_interactive_progress(db, user_id, item)
    if not report or report["stages_completed"] != 4 or len(report["explanation"].strip()) < 20:
        raise HTTPException(422, "Заверши четыре этапа лаборатории и напиши объяснение (не менее 20 символов). Дождись сохранения практики.")
