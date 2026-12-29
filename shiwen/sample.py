"""Temporary examples, passed through the same importer as other sources."""

from __future__ import annotations

from . import devices, library
from .contracts import Batch, DeviceCreate, Incoming, ScopeCreate, Settings
from .db import day, midnight, put, rows
from .ingest import ingest

_TURNS = (
    (
        14,
        "观察夜空",
        "为什么长曝光能拍到星轨？",
        "长曝光会记录恒星在画面中的连续位置。因为地球自转，固定相机中的星点会沿弧线移动。",
    ),
    (
        12,
        "算法手记",
        "二分查找为什么比逐项查找快？",
        "在列表有序时，与中间元素比较就可以排除一半候选，这使得查找次数随列表长度呈对数增长。",
    ),
    (
        10,
        "Readings",
        "How does a stable sort preserve order?",
        "A stable sort keeps equal keys in their input order, which allows sorting by multiple keys in successive passes.",
    ),
    (
        8,
        "观察夜空",
        "月亮升起时为什么看起来特别大？",
        "月亮靠近地平线时，周围的景物可以影响人对它大小的判断。",
    ),
    (
        4,
        "光线与镜头",
        "为什么缩小光圈能增加景深？",
        "在焦距和对焦距离不变时，缩小光圈会减小离焦点形成的弥散圆，从而扩大看起来清晰的范围。",
    ),
    (
        2,
        "Readings",
        "Why do shadows look softer under a cloudy sky?",
        "An overcast sky acts as a large source of light, which illuminates an object from many directions and makes the edges of its shadow less distinct.",
    ),
    (
        1,
        "算法手记",
        "二分查找为什么比逐项查找快？",
        "在列表有序时，与中间元素比较就可以排除一半候选，这使得查找次数随列表长度呈对数增长。",
    ),
    (
        1,
        "光线与镜头",
        "拍摄瀑布时，为什么慢快门会让水流显得平滑？",
        "因为曝光期间水流的位置持续变化，传感器把不同位置的反射光累积到一幅画面里。",
    ),
    (
        1,
        "Readings",
        "Why does a prism separate colors?",
        "A prism bends different wavelengths by different amounts because the refractive index of its material varies with wavelength.",
    ),
    (
        1,
        "观察夜空",
        "为什么固定相机拍摄的星轨是圆弧？",
        "由于地球自转，星空看起来绕天极运动，照片上留下了圆弧状的轨迹。",
    ),
)


def populate(env) -> None:
    if not env.demo:
        raise ValueError("sample_only")
    at = env.clock()
    today = midnight(day(at))
    first_at = today - 16 * 86400
    with env.database.session(write=True) as db:
        put(db, "demo", True)
        put(db, "prefs", Settings(locale="zh-CN").model_dump())
        sid = devices.create_scope(
            db,
            ScopeCreate(
                kind="snapshot",
                account="Sample",
                workspace="Personal",
                project="Studio",
                label="手记 · Field notes",
                first_at=first_at,
                retention="body",
                personal=True,
            ),
            at,
        )
        enrollment = devices.enroll(
            db, DeviceCreate(label="示例 · Sample", scope_ids=[sid], permissions=["sync"]), at
        )
        auth = devices.pair(db, enrollment["code"], at)
        device = devices.authorize(db, "Bearer " + auth["token"], at, permission="sync")
        entries = []
        for index, (days, title, question, answer) in enumerate(_TURNS):
            sent = today - days * 86400 + (8 + index) * 3600 + index * 127
            for i, text in enumerate((question, answer)):
                entries.append(
                    Incoming(
                        personal=True,
                        thread_id=f"sample-{index}",
                        message_id=f"m-{index}-{i}",
                        sent_at=sent + 35 * i,
                        role="assistant" if i else "user",
                        text=text,
                        title=title,
                        parent_id=f"m-{index}-0" if i else None,
                    )
                )
        ingest(
            db,
            device,
            Batch(
                batch_id="example",
                scope_id=sid,
                revision=1,
                start=first_at,
                stop=today,
                status="success",
                messages=entries,
            ),
            at,
        )
        db.execute("UPDATE devices SET token_digest=NULL")
    env.pipeline.drain()
    with env.database.session(write=True) as db:
        for i, item in enumerate(
            rows(db, "SELECT * FROM active_versions WHERE eligible ORDER BY first_at LIMIT 3")
        ):
            library.edit(
                db,
                item["knowledge_id"],
                item["version_id"],
                {"status": "confirmed", "preference": "important" if i == 0 else "auto"},
                at,
            )
