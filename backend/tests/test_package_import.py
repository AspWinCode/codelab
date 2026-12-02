from app.services.package_import import validate_package


def _package():
    return {
        "course": {"title": "Snap", "module": {"key": "module-01"}},
        "asset_manifest": [
            {"id": "kodik", "filename": "kodik.png", "url": "/uploads/kodik.png"},
        ],
        "nodes": [
            {"key": "module-01", "type": "module", "title": "Модуль", "position": 0},
            {"key": "lesson-01", "type": "topic", "title": "Урок", "parent_key": "module-01", "position": 0},
            {"key": "practice", "type": "snap_task", "title": "Практика", "parent_key": "lesson-01", "position": 0,
             "steps": [{"title": "Шаг", "content": "<p>Готово</p>", "assets": [{"id": "kodik", "kind": "sprite", "filename": "kodik.png", "url": "/uploads/kodik.png"}]}]},
        ],
    }


def test_package_preview_accepts_direct_topics_and_reports_bridge_warning():
    result = validate_package(_package(), ["kodik.png"])

    assert result.valid is True
    assert result.lessons == 1
    assert result.snap_tasks == 1
    assert result.missing_assets == []
    assert any("подмодуль" in warning for warning in result.warnings)


def test_package_preview_reports_missing_assets():
    result = validate_package(_package(), [])

    assert result.valid is False
    assert result.missing_assets == ["kodik"]
