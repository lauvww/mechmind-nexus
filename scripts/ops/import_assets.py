"""按仓库 assets3d/seed.json 幂等导入三维资产。

用于换库/重装后恢复 `assets3d/models` 与 `assets3d/manifests` 里的资产；
已存在同名资产跳过，不覆盖教师后续修改。默认只预演，``--apply`` 才写库。

用法（容器内）：
    python scripts/ops/import_assets.py --dry-run
    python scripts/ops/import_assets.py --apply
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

PROJ = Path(__file__).resolve().parents[2]
SERVER = PROJ / "server"
if str(SERVER) not in sys.path:
    sys.path.insert(0, str(SERVER))

from sqlmodel import Session, select  # noqa: E402

from app.config import settings  # noqa: E402
from app.db import engine  # noqa: E402
from app.models import (  # noqa: E402
    Asset3D,
    AssetCategory,
    Course,
    KnowledgePoint,
    KnowledgePointAsset3D,
    MediaFile,
    User,
)
from app.models.user import UserRole  # noqa: E402


def load_seed() -> list[dict]:
    path = PROJ / "assets3d/seed.json"
    return json.loads(path.read_text(encoding="utf-8"))


def ensure_media(session: Session, glb: str, uploader_id: int | None) -> MediaFile | None:
    if not glb:
        return None
    source = PROJ / "assets3d/models" / glb
    if not source.exists():
        raise FileNotFoundError(f"缺少 GLB：{source}")
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    stored_path = f"{digest[:2]}/{digest[:32]}.glb"
    target = settings.upload_path / stored_path
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
    existing = session.exec(select(MediaFile).where(MediaFile.stored_path == stored_path)).first()
    if existing is not None:
        return existing
    media = MediaFile(
        filename=source.name,
        stored_path=stored_path,
        mime="model/gltf-binary",
        size=len(data),
        uploader_id=uploader_id,
    )
    session.add(media)
    session.flush()
    return media


def resolve_ids(session: Session, entry: dict) -> tuple[str | None, int | None, int | None]:
    course_uuid = None
    kp_id = None
    course_name = entry.get("course")
    if course_name:
        course = session.exec(select(Course).where(Course.name == course_name)).first()
        if course is None:
            raise LookupError(f"缺少课程：{course_name}")
        course_uuid = course.course_uuid
        code = entry.get("kp_code")
        if code:
            point = session.exec(
                select(KnowledgePoint).where(
                    KnowledgePoint.course_id == course.id, KnowledgePoint.code == code
                )
            ).first()
            if point is None:
                raise LookupError(f"缺少知识点：{course_name} / {code}")
            kp_id = point.id
    category_id = None
    category_name = entry.get("category")
    if category_name:
        category = session.exec(select(AssetCategory).where(AssetCategory.name == category_name)).first()
        category_id = category.id if category else None
    return course_uuid, kp_id, category_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="真正写库；默认只预演")
    parser.add_argument("--dry-run", action="store_true", help="只打印将要导入的资产")
    args = parser.parse_args()
    apply = args.apply and not args.dry_run

    seed = load_seed()
    with Session(engine) as session:
        admin = session.exec(select(User).where(User.role == UserRole.ADMIN)).first()
        uploader_id = admin.id if admin else None
        created = skipped = failed = 0
        for entry in seed:
            name = entry["name"]
            existing = session.exec(select(Asset3D).where(Asset3D.name == name)).first()
            try:
                course_uuid, kp_id, category_id = resolve_ids(session, entry)
                if existing is not None:
                    # 已有资产不覆盖；若 seed 指定的知识点关联缺失，幂等补关联
                    if kp_id is not None and apply:
                        linked = session.exec(
                            select(KnowledgePointAsset3D).where(
                                KnowledgePointAsset3D.knowledge_point_id == kp_id,
                                KnowledgePointAsset3D.asset_id == existing.id,
                            )
                        ).first()
                        if linked is None:
                            session.add(
                                KnowledgePointAsset3D(
                                    knowledge_point_id=kp_id,
                                    asset_id=int(existing.id),
                                    display_role="supplementary",
                                    focus_nodes=[],
                                    node_notes={},
                                    learning_note="",
                                    display_order=10,
                                    created_by=uploader_id,
                                )
                            )
                            session.commit()
                    skipped += 1
                    continue
                manifest_path = PROJ / "assets3d/manifests" / f"{name}.json"
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                media = ensure_media(session, entry.get("glb") or "", uploader_id) if apply else None
                asset = Asset3D(
                    course_uuid=course_uuid,
                    category_id=category_id,
                    name=name,
                    glb_path=media.media_uuid if media else "",
                    manifest=manifest,
                    hotspots=[],
                    status=entry.get("status", "draft"),
                    owner_id=uploader_id,
                )
                session.add(asset)
                session.flush()
                if kp_id is not None:
                    session.add(
                        KnowledgePointAsset3D(
                            knowledge_point_id=kp_id,
                            asset_id=int(asset.id),
                            display_role="supplementary",
                            focus_nodes=[],
                            node_notes={},
                            learning_note="",
                            display_order=10,
                            created_by=uploader_id,
                        )
                    )
                if apply:
                    session.commit()
                else:
                    session.rollback()
                created += 1
                print(f"{'导入' if apply else '将导入'}：{name}")
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                failed += 1
                print(f"跳过（{name}）：{exc}")
        print(f"完成：新增 {created}，已存在 {skipped}，失败 {failed}，模式={'写库' if apply else '预演'}")
        return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
