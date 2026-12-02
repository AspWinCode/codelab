"""Предпросмотр и импорт lesson-package в Codelab.

По умолчанию выполняется только preview. Для создания черновика нужен --execute;
для публикации дополнительно --publish.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import mimetypes
import os
from pathlib import Path

import httpx


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and key and not key.startswith("#"):
            values[key.strip()] = value.strip().strip('"')
    return values


def multipart_files(package_path: Path, package: dict, assets_dir: Path):
    files = [("package", (package_path.name, package_path.read_bytes(), "application/json"))]
    for asset in package.get("asset_manifest", []):
        candidates = []
        if asset.get("path"):
            candidates.append(assets_dir / Path(str(asset["path"])))
        if asset.get("filename"):
            candidates.append(assets_dir / str(asset["filename"]))
        source = next((path for path in candidates if path.is_file()), None)
        if source is None:
            raise SystemExit(f"Не найден ассет {asset.get('id')}: {candidates[0] if candidates else 'нет пути'}")
        content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
        files.append(("assets", (source.name, source.read_bytes(), content_type)))
    return files


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--course-id", type=int, required=True)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--assets-dir", type=Path, default=Path("."))
    parser.add_argument("--base-url", default=os.getenv("CODELAB_BASE_URL", "https://codelab.tirskix.space"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"))
    parser.add_argument("--staff-ref", default=os.getenv("CODELAB_STAFF_REF", ""))
    parser.add_argument("--staff-name", default=os.getenv("CODELAB_STAFF_NAME", ""))
    parser.add_argument("--staff-role", default=os.getenv("CODELAB_STAFF_ROLE", "methodist"))
    parser.add_argument("--execute", action="store_true", help="создать черновик после успешного preview")
    parser.add_argument("--publish", action="store_true", help="опубликовать после импорта")
    args = parser.parse_args()

    package = json.loads(args.package.read_text(encoding="utf-8"))
    env = read_env(args.env_file)
    secret = os.getenv("SSO_KODEX_SHARED_SECRET", env.get("SSO_KODEX_SHARED_SECRET", ""))
    if not secret:
        raise SystemExit("Не найден SSO_KODEX_SHARED_SECRET")
    if not args.staff_ref or not args.staff_name:
        raise SystemExit("Нужно указать --staff-ref и --staff-name")

    signature = hmac.new(secret.encode(), args.staff_ref.encode(), hashlib.sha256).hexdigest()
    params = {"staff_external_ref": args.staff_ref, "staff_full_name": args.staff_name, "staff_role": args.staff_role}
    headers = {"X-LP-Signature": signature}
    files = multipart_files(args.package, package, args.assets_dir)

    with httpx.Client(base_url=args.base_url.rstrip("/"), timeout=60) as client:
        preview = client.post(f"/api/lms-admin/courses/{args.course_id}/import-package/preview", params=params, headers=headers, files=files)
        print(json.dumps(preview.json(), ensure_ascii=False, indent=2))
        preview.raise_for_status()
        if not preview.json().get("valid"):
            return 2
        if not args.execute:
            return 0
        result = client.post(
            f"/api/lms-admin/courses/{args.course_id}/import-package",
            params={**params, "publish": str(args.publish).lower()},
            headers=headers,
            files=files,
        )
        print(json.dumps(result.json(), ensure_ascii=False, indent=2))
        result.raise_for_status()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
