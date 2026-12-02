"""Импорт учебных пакетов Codelab.

Пакет — это промежуточный JSON-формат для сборки курса вне LMS. Сервис
преобразует его в обычные LearningItem и загружает приложенные изображения
через общий безопасный механизм uploads.
"""
from __future__ import annotations

import copy
import json
from pathlib import PurePosixPath
from typing import Any, Iterable

from fastapi import HTTPException, UploadFile
from sqlalchemy.orm import Session

from app.schemas import (
    LearningItemCreate,
    PackageImportPreviewOut,
    PackageImportResultOut,
    QuizQuestion,
    SnapAsset,
    SnapStep,
)
from app.services.course_admin import create_item
from app.services.uploads import save_upload


CONTENT_TYPES = {"theory", "quiz", "snap_task", "video", "file", "link", "manual", "checkpoint", "project"}
STRUCTURAL_TYPES = {"module", "submodule", "topic", "subtopic"}


def _nodes(package: dict[str, Any]) -> list[dict[str, Any]]:
    nodes = package.get("nodes")
    if not isinstance(nodes, list) or not nodes:
        raise ValueError("Поле nodes должно быть непустым массивом")
    if any(not isinstance(node, dict) for node in nodes):
        raise ValueError("Каждый элемент nodes должен быть объектом")
    return nodes


def _manifest(package: dict[str, Any]) -> list[dict[str, Any]]:
    manifest = package.get("asset_manifest", [])
    if not isinstance(manifest, list):
        raise ValueError("Поле asset_manifest должно быть массивом")
    return manifest


def _file_keys(name: str) -> set[str]:
    normalized = name.replace("\\", "/").lstrip("./")
    return {normalized, PurePosixPath(normalized).name}


def _course_title(package: dict[str, Any]) -> str:
    return str(package.get("course", {}).get("title", "")).strip()


def _module_node(package: dict[str, Any], nodes: list[dict[str, Any]]) -> dict[str, Any]:
    module_key = package.get("course", {}).get("module", {}).get("key")
    module = next((node for node in nodes if node.get("key") == module_key), None)
    if not module:
        raise ValueError("В nodes не найден узел модуля из course.module.key")
    if module.get("type") != "module":
        raise ValueError("Узел course.module.key должен иметь type=module")
    return module


def validate_package(package: dict[str, Any], uploaded_names: Iterable[str] = ()) -> PackageImportPreviewOut:
    errors: list[str] = []
    warnings: list[str] = []
    try:
        nodes = _nodes(package)
        manifest = _manifest(package)
        module = _module_node(package, nodes)
    except ValueError as exc:
        return PackageImportPreviewOut(
            valid=False, course_title=_course_title(package), module_title="",
            nodes=0, lessons=0, lectures=0, quizzes=0, snap_tasks=0,
            assets=0, errors=[str(exc)],
        )

    keys = [node.get("key") for node in nodes]
    if any(not isinstance(key, str) or not key for key in keys):
        errors.append("У каждого узла должен быть непустой key")
    if len(set(keys)) != len(keys):
        errors.append("В nodes есть повторяющиеся key")
    key_set = set(keys)
    for node in nodes:
        parent_key = node.get("parent_key")
        if parent_key is not None and parent_key not in key_set:
            errors.append(f"{node.get('key', '?')}: родитель {parent_key} не найден")
        unlock_after = node.get("unlock_after")
        if unlock_after and unlock_after not in key_set:
            errors.append(f"{node.get('key', '?')}: unlock_after {unlock_after} не найден")
        node_type = node.get("type")
        if node_type not in CONTENT_TYPES | STRUCTURAL_TYPES:
            errors.append(f"{node.get('key', '?')}: неподдерживаемый тип {node_type}")
        if node_type == "snap_task" and not node.get("steps"):
            errors.append(f"{node.get('key', '?')}: у snap_task нет steps")
        if node_type == "quiz" and not node.get("quiz_questions"):
            errors.append(f"{node.get('key', '?')}: у quiz нет quiz_questions")

    topics = [node for node in nodes if node.get("type") == "topic"]
    if any(node.get("parent_key") == module.get("key") for node in topics):
        warnings.append("Темы будут помещены в автоматически созданный подмодуль «Уроки модуля»")

    uploaded = set()
    for name in uploaded_names:
        uploaded.update(_file_keys(name))
    missing_assets: list[str] = []
    for asset in manifest:
        if not isinstance(asset, dict) or not asset.get("id"):
            errors.append("Каждый asset_manifest должен содержать id")
            continue
        candidates = set()
        if asset.get("filename"):
            candidates.update(_file_keys(str(asset["filename"])))
        if asset.get("path"):
            candidates.update(_file_keys(str(asset["path"])))
        url = str(asset.get("url", ""))
        if not (candidates & uploaded) and not url.startswith("http"):
            missing_assets.append(str(asset.get("id")))

    return PackageImportPreviewOut(
        valid=not errors and not missing_assets,
        course_title=_course_title(package),
        module_title=str(module.get("title", "")),
        nodes=len(nodes),
        lessons=len(topics),
        lectures=sum(node.get("type") == "theory" for node in nodes),
        quizzes=sum(node.get("type") == "quiz" for node in nodes),
        snap_tasks=sum(node.get("type") == "snap_task" for node in nodes),
        assets=len(manifest),
        missing_assets=missing_assets,
        errors=errors,
        warnings=warnings,
    )


async def _upload_assets(
    package: dict[str, Any], files: list[UploadFile],
) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
    manifest = _manifest(package)
    by_key: dict[str, UploadFile] = {}
    for file in files:
        for key in _file_keys(file.filename or ""):
            by_key.setdefault(key, file)

    urls: dict[str, str] = {}
    metadata: dict[str, dict[str, Any]] = {}
    for asset in manifest:
        candidates: list[str] = []
        if asset.get("filename"):
            candidates.extend(_file_keys(str(asset["filename"])))
        if asset.get("path"):
            candidates.extend(_file_keys(str(asset["path"])))
        file = next((by_key[key] for key in candidates if key in by_key), None)
        if file is None:
            url = str(asset.get("url", ""))
            if not url.startswith("http"):
                raise HTTPException(status_code=422, detail=f"Не приложен ассет {asset.get('id')}")
            urls[str(asset["id"])] = url
            metadata[str(asset["id"])] = {"content_type": asset.get("content_type", "image/png"), "size": 0}
            continue
        uploaded = await save_upload(file.filename or str(asset.get("filename", "asset.png")), file.read)
        urls[str(asset["id"])] = uploaded.url
        metadata[str(asset["id"])] = {"content_type": uploaded.content_type, "size": uploaded.size}
    return urls, metadata


def _description(node: dict[str, Any]) -> str | None:
    description = node.get("description")
    mechanics = node.get("mechanics")
    if mechanics:
        extra = "<p><strong>Механики:</strong> " + ", ".join(map(str, mechanics)) + "</p>"
        description = (str(description) if description else "") + extra
    return description or None


def _steps(node: dict[str, Any], asset_urls: dict[str, str], asset_meta: dict[str, dict[str, Any]]) -> list[SnapStep] | None:
    if node.get("type") != "snap_task":
        return None
    result: list[SnapStep] = []
    for raw_step in node.get("steps", []):
        step = copy.deepcopy(raw_step)
        converted_assets = []
        for raw_asset in step.get("assets", []):
            asset = dict(raw_asset)
            asset_id = str(asset.get("id", ""))
            if asset_id in asset_urls:
                asset["url"] = asset_urls[asset_id]
                asset.update(asset_meta.get(asset_id, {}))
            converted_assets.append(SnapAsset(**asset))
        result.append(SnapStep(title=str(step.get("title", "")), content=str(step.get("content", "")), assets=converted_assets))
    return result


def _quiz_questions(node: dict[str, Any]) -> list[QuizQuestion] | None:
    if node.get("type") != "quiz":
        return None
    return [QuizQuestion(**question) for question in node.get("quiz_questions", [])]


async def import_package(
    db: Session, course_id: int, package: dict[str, Any], files: list[UploadFile],
) -> PackageImportResultOut:
    preview = validate_package(package, [file.filename or "" for file in files])
    if not preview.valid:
        raise HTTPException(status_code=422, detail=preview.model_dump())
    nodes = _nodes(package)
    module = _module_node(package, nodes)
    asset_urls, asset_meta = await _upload_assets(package, files)

    created: dict[str, int] = {}
    module_payload = LearningItemCreate(
        type="module", title=module["title"], description=_description(module),
        position=int(module.get("position", 0)),
    )
    module_item = create_item(db, course_id, module_payload)
    created[module["key"]] = module_item.id

    # Codelab enforces module → submodule → topic. Пакеты могут быть проще и
    # содержать темы сразу внутри модуля, поэтому создаём технический уровень.
    topic_keys = {node.get("key") for node in nodes if node.get("type") == "topic"}
    needs_bridge = any(node.get("parent_key") == module.get("key") for node in nodes if node.get("type") == "topic")
    if needs_bridge:
        bridge = create_item(db, course_id, LearningItemCreate(
            type="submodule", title="Уроки модуля", parent_id=module_item.id, position=0,
        ))
        created["__bridge_submodule__"] = bridge.id

    remaining = [node for node in nodes if node.get("key") != module.get("key")]
    remaining.sort(key=lambda node: (str(node.get("parent_key") or ""), int(node.get("position", 0))))
    while remaining:
        progress = False
        for node in remaining[:]:
            parent_key = node.get("parent_key")
            if parent_key not in created and not (needs_bridge and parent_key == module.get("key")):
                continue
            parent_id = created.get(parent_key)
            if needs_bridge and node.get("type") == "topic" and parent_key == module.get("key"):
                parent_id = created["__bridge_submodule__"]
            unlock_rules = {}
            if node.get("unlock_after"):
                unlock_rules = {"after_item_id": created.get(node["unlock_after"])}
            payload = LearningItemCreate(
                type=node["type"], title=node["title"], description=_description(node),
                content=node.get("content"), parent_id=parent_id,
                position=int(node.get("position", 0)), unlock_rules=unlock_rules,
                steps=_steps(node, asset_urls, asset_meta),
                quiz_questions=_quiz_questions(node),
            )
            item = create_item(db, course_id, payload)
            created[node["key"]] = item.id
            remaining.remove(node)
            progress = True
        if not progress:
            raise HTTPException(status_code=422, detail="Не удалось построить иерархию nodes: проверьте parent_key")

    return PackageImportResultOut(
        course_id=course_id, created_items=len(created) - (1 if "__bridge_submodule__" in created else 0),
        uploaded_assets=sum(1 for meta in asset_meta.values() if meta.get("size", 0) > 0),
        asset_urls=asset_urls, published=False,
    )
