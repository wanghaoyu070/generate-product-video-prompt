#!/usr/bin/env python3
"""Validate a structured product-video plan and compile the paid API prompt."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Sequence


SCHEMA_VERSION = 2
PROMPT_PREFIX = "请严格基于本次上传的商品参考图片进行视频生成。"
MIN_PROMPT_CHARS = 800
RECOMMENDED_MIN_PROMPT_CHARS = 1200
TARGET_PROMPT_CHARS = 2200
MAX_PROMPT_CHARS = 2400
CREATIVE_ROUTES = {
    "wearable_showcase",
    "functional_demo",
    "detail_montage",
    "hero_product",
}
DIRECTOR_FIELDS = (
    "objective",
    "audience",
    "hook",
    "scene",
    "visual_style",
    "pacing",
    "visual_arc",
    "audio_arc",
    "closing",
)
SHOT_TEXT_FIELDS = (
    "purpose",
    "start_frame",
    "motion",
    "end_frame",
    "camera",
    "transition",
)
SCORE_LIMITS = {
    "product_fidelity": 30,
    "executability": 20,
    "continuity": 15,
    "reference_alignment": 15,
    "audio_design": 10,
    "platform_safety": 10,
}


class PlanValidationError(RuntimeError):
    """Expected user-facing plan validation failure."""


def emit(key: str, value: object) -> None:
    print(f"{key}={value}")


def _read_json(path_arg: str | Path) -> dict[str, Any]:
    path = Path(path_arg).expanduser().resolve()
    if not path.is_file():
        raise PlanValidationError(f"计划文件不存在：{path}")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise PlanValidationError("计划文件必须使用 UTF-8 编码。") from exc
    except json.JSONDecodeError as exc:
        raise PlanValidationError(f"计划文件不是有效 JSON：{exc}") from exc
    if not isinstance(payload, dict):
        raise PlanValidationError("计划文件顶层必须是 JSON 对象。")
    return payload


def _text(value: object, path: str, errors: list[str]) -> str:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{path} 必须是非空文本")
        return ""
    return value.strip()


def _bounded_text(
    value: object,
    path: str,
    errors: list[str],
    *,
    minimum: int,
    maximum: int,
) -> str:
    text = _text(value, path, errors)
    if text and len(text) < minimum:
        errors.append(f"{path} 至少需要 {minimum} 个字符")
    if text and len(text) > maximum:
        errors.append(f"{path} 不得超过 {maximum} 个字符")
    return text


def _text_list(value: object, path: str, errors: list[str], minimum: int = 1) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"{path} 必须是文本数组")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        text = _text(item, f"{path}[{index}]", errors)
        if text:
            result.append(text)
    if len(result) < minimum:
        errors.append(f"{path} 至少需要 {minimum} 项")
    return result


def _number(value: object, path: str, errors: list[str]) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        errors.append(f"{path} 必须是数字")
        return None
    return float(value)


def validate_plan(plan: dict[str, Any], image_count: int) -> None:
    errors: list[str] = []
    if plan.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version 必须为 {SCHEMA_VERSION}")
    if not 1 <= image_count <= 7:
        errors.append("图片数量必须为 1～7 张")

    product = plan.get("product_bible")
    if not isinstance(product, dict):
        errors.append("product_bible 必须是对象")
        product = {}
    _text(product.get("category"), "product_bible.category", errors)
    _text_list(product.get("canonical_features"), "product_bible.canonical_features", errors, 3)
    _text_list(product.get("immutable_constraints"), "product_bible.immutable_constraints", errors, 3)
    _text_list(product.get("uncertain_features", []), "product_bible.uncertain_features", errors, 0)

    manifest = product.get("image_manifest")
    manifest_indices: set[int] = set()
    if not isinstance(manifest, list):
        errors.append("product_bible.image_manifest 必须是数组")
        manifest = []
    for index, item in enumerate(manifest):
        path = f"product_bible.image_manifest[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{path} 必须是对象")
            continue
        image_index = item.get("image_index")
        if isinstance(image_index, bool) or not isinstance(image_index, int):
            errors.append(f"{path}.image_index 必须是整数")
        elif not 1 <= image_index <= image_count:
            errors.append(f"{path}.image_index 超出图片范围")
        elif image_index in manifest_indices:
            errors.append(f"{path}.image_index 重复")
        else:
            manifest_indices.add(image_index)
        _text(item.get("role"), f"{path}.role", errors)
        _text(item.get("evidence"), f"{path}.evidence", errors)
    if manifest_indices != set(range(1, image_count + 1)):
        errors.append("image_manifest 必须按上传顺序完整覆盖每张图片")

    route = plan.get("creative_route")
    if route not in CREATIVE_ROUTES:
        errors.append("creative_route 必须是 wearable_showcase、functional_demo、detail_montage 或 hero_product")

    director = plan.get("director_brief")
    if not isinstance(director, dict):
        errors.append("director_brief 必须是对象")
        director = {}
    for field in DIRECTOR_FIELDS:
        _text(director.get(field), f"director_brief.{field}", errors)

    shots = plan.get("shots")
    if not isinstance(shots, list):
        errors.append("shots 必须是数组")
        shots = []
    if not 4 <= len(shots) <= 5:
        errors.append("10 秒商品视频必须规划 4～5 个镜头")
    previous_end = 0.0
    shot_ids: set[int] = set()
    for index, shot in enumerate(shots):
        path = f"shots[{index}]"
        if not isinstance(shot, dict):
            errors.append(f"{path} 必须是对象")
            continue
        shot_id = shot.get("shot_id")
        if isinstance(shot_id, bool) or not isinstance(shot_id, int):
            errors.append(f"{path}.shot_id 必须是整数")
        elif shot_id != index + 1 or shot_id in shot_ids:
            errors.append(f"{path}.shot_id 必须从 1 连续编号")
        else:
            shot_ids.add(shot_id)
        start = _number(shot.get("start"), f"{path}.start", errors)
        end = _number(shot.get("end"), f"{path}.end", errors)
        if start is not None and abs(start - previous_end) > 0.001:
            errors.append(f"{path}.start 必须与上一镜头结束时间连续")
        if start is not None and end is not None:
            if end <= start:
                errors.append(f"{path}.end 必须大于 start")
            elif end - start < 1.2:
                errors.append(f"{path} 时长至少为 1.2 秒")
            previous_end = end
        for field in SHOT_TEXT_FIELDS:
            _text(shot.get(field), f"{path}.{field}", errors)
        references = shot.get("reference_images")
        if not isinstance(references, list) or not references:
            errors.append(f"{path}.reference_images 至少包含一张参考图")
        else:
            for ref in references:
                if isinstance(ref, bool) or not isinstance(ref, int) or ref not in manifest_indices:
                    errors.append(f"{path}.reference_images 包含无效图片编号")
        audio = shot.get("audio")
        if not isinstance(audio, dict):
            errors.append(f"{path}.audio 必须是对象")
            audio = {}
        _text(audio.get("music"), f"{path}.audio.music", errors)
        _text(audio.get("sfx"), f"{path}.audio.sfx", errors)
        _text_list(shot.get("constraints"), f"{path}.constraints", errors, 1)
    if shots and abs(previous_end - 10.0) > 0.001:
        errors.append("最后一个镜头必须准确结束于 10.0 秒")

    delivery = plan.get("delivery_brief")
    if not isinstance(delivery, dict):
        errors.append("delivery_brief 必须是对象")
        delivery = {}
    _bounded_text(
        delivery.get("product_anchor"),
        "delivery_brief.product_anchor",
        errors,
        minimum=60,
        maximum=220,
    )
    _bounded_text(
        delivery.get("scene_style"),
        "delivery_brief.scene_style",
        errors,
        minimum=25,
        maximum=120,
    )
    _bounded_text(
        delivery.get("audio_style"),
        "delivery_brief.audio_style",
        errors,
        minimum=20,
        maximum=80,
    )
    _bounded_text(
        delivery.get("global_constraints"),
        "delivery_brief.global_constraints",
        errors,
        minimum=60,
        maximum=240,
    )
    delivery_shots = delivery.get("shot_instructions")
    if not isinstance(delivery_shots, list):
        errors.append("delivery_brief.shot_instructions 必须是数组")
        delivery_shots = []
    if len(delivery_shots) != len(shots):
        errors.append("delivery_brief.shot_instructions 必须与 shots 一一对应")
    for index, item in enumerate(delivery_shots):
        path = f"delivery_brief.shot_instructions[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{path} 必须是对象")
            continue
        if item.get("shot_id") != index + 1:
            errors.append(f"{path}.shot_id 必须从 1 连续编号")
        instruction = _bounded_text(
            item.get("instruction"),
            f"{path}.instruction",
            errors,
            minimum=40,
            maximum=190,
        )
        for marker in ("首帧", "动作", "尾帧"):
            if instruction and marker not in instruction:
                errors.append(f"{path}.instruction 必须包含“{marker}”")
        _bounded_text(
            item.get("audio_cue"),
            f"{path}.audio_cue",
            errors,
            minimum=4,
            maximum=45,
        )

    _text_list(plan.get("global_negative_constraints"), "global_negative_constraints", errors, 5)

    review = plan.get("quality_review")
    if not isinstance(review, dict):
        errors.append("quality_review 必须是对象")
        review = {}
    scores = review.get("scores")
    score_total = 0
    if not isinstance(scores, dict):
        errors.append("quality_review.scores 必须是对象")
        scores = {}
    for field, limit in SCORE_LIMITS.items():
        value = scores.get(field)
        if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= limit:
            errors.append(f"quality_review.scores.{field} 必须是 0～{limit} 的整数")
        else:
            score_total += value
    evidence = review.get("evidence")
    if not isinstance(evidence, dict):
        errors.append("quality_review.evidence 必须是对象")
        evidence = {}
    for field in SCORE_LIMITS:
        _text(evidence.get(field), f"quality_review.evidence.{field}", errors)
    total = review.get("total")
    if total != score_total:
        errors.append("quality_review.total 必须等于各项评分之和")
    if isinstance(total, int) and total < 85:
        errors.append("quality_review.total 必须达到 85 分")
    blocking = review.get("blocking_issues")
    if not isinstance(blocking, list):
        errors.append("quality_review.blocking_issues 必须是数组")
    elif blocking:
        errors.append("存在 blocking_issues，必须修订后才能编译")
    revision_round = review.get("revision_round")
    if isinstance(revision_round, bool) or not isinstance(revision_round, int) or not 0 <= revision_round <= 2:
        errors.append("quality_review.revision_round 必须是 0～2 的整数")

    if errors:
        raise PlanValidationError("计划校验失败：\n- " + "\n- ".join(errors))


def _join(items: Sequence[str]) -> str:
    return "、".join(item.strip().rstrip("。；") for item in items if item.strip())


def compile_prompt(plan: dict[str, Any]) -> str:
    delivery = plan["delivery_brief"]
    if plan["creative_route"] == "hero_product":
        continuity_rule = (
            "所有镜头必须保持同一商品实体、同一材质、同一颜色版本和连续空间逻辑；"
            "镜头动作必须能从开始画面真实到达结束画面，不得用无关特效掩盖商品"
        )
    else:
        continuity_rule = (
            "所有镜头必须保持同一商品、同一人物身份、同一穿搭关系和连续空间逻辑；"
            "镜头动作必须能从开始画面真实到达结束画面，不得用无关特效掩盖商品"
        )
    segments = [
        PROMPT_PREFIX,
        "生成一支严格 10.0 秒、9:16 竖屏、1080×1920、30fps、写实摄影质感的商品视频",
        "参考图按 Image 编号联合还原同一商品，不做轮播、拼贴或画中画",
        f"商品锚点：{delivery['product_anchor']}",
        f"场景与风格：{delivery['scene_style']}",
    ]
    for shot, compact in zip(plan["shots"], delivery["shot_instructions"]):
        refs = "、".join(f"Image {index}" for index in shot["reference_images"])
        instruction = compact["instruction"].strip().rstrip("。；")
        audio_cue = compact["audio_cue"].strip().rstrip("。；")
        segments.append(
            f"{shot['start']:.1f}～{shot['end']:.1f} 秒（{refs}）：{instruction}；"
            f"同步音效：{audio_cue}"
        )
    segments.extend(
        [
            (
                f"全片声音：{delivery['audio_style'].strip().rstrip('。；')}；"
                "背景音乐从 0.0 秒立即开始并稳定连续到 10.0 秒，"
                "无歌词、无人声、无可识别版权旋律，音效轻量同步，首尾可循环"
            ),
            f"硬性限制：{delivery['global_constraints']}",
            continuity_rule,
        ]
    )
    prompt = "。".join(segment.strip().rstrip("。") for segment in segments if segment.strip()) + "。"
    if len(prompt) < MIN_PROMPT_CHARS:
        raise PlanValidationError(
            f"API 提示词仅 {len(prompt)} 个字符，少于安全下限 {MIN_PROMPT_CHARS}；"
            "请补足商品锚点或镜头执行指令。"
        )
    if len(prompt) > MAX_PROMPT_CHARS:
        raise PlanValidationError(
            f"API 提示词为 {len(prompt)} 个字符，超过硬上限 {MAX_PROMPT_CHARS}；"
            "请继续压缩 delivery_brief，不得截断或绕过编译器。"
        )
    return prompt


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical_plan(plan: dict[str, Any]) -> bytes:
    return json.dumps(plan, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _validate_image_paths(image_args: Sequence[str]) -> list[Path]:
    if not 1 <= len(image_args) <= 7:
        raise PlanValidationError("图片数量必须为 1～7 张。")
    paths: list[Path] = []
    for raw in image_args:
        path = Path(raw).expanduser().resolve()
        if not path.is_file() or path.stat().st_size <= 0:
            raise PlanValidationError(f"图片不存在、不可读取或为空：{path}")
        paths.append(path)
    return paths


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=f".{path.name}.", delete=False) as handle:
        temp_path = Path(handle.name)
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(temp_path, path)
    finally:
        temp_path.unlink(missing_ok=True)


def compile_artifacts(
    plan_path: str | Path,
    image_args: Sequence[str],
    prompt_path: str | Path,
    lock_path: str | Path,
) -> dict[str, Any]:
    plan = _read_json(plan_path)
    images = _validate_image_paths(image_args)
    validate_plan(plan, len(images))
    prompt = compile_prompt(plan)
    prompt_bytes = prompt.encode("utf-8")
    image_records = [
        {"index": index, "size": path.stat().st_size, "sha256": _sha256_file(path)}
        for index, path in enumerate(images, start=1)
    ]
    plan_sha = _sha256_bytes(_canonical_plan(plan))
    prompt_sha = _sha256_bytes(prompt_bytes)
    identity = json.dumps(
        {"plan_sha256": plan_sha, "prompt_sha256": prompt_sha, "images": image_records},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    plan_id = _sha256_bytes(identity)[:20]
    lock = {
        "lock_version": 1,
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "prompt_sha256": prompt_sha,
        "images": image_records,
        "created_at": dt.datetime.now(dt.timezone.utc).isoformat(),
    }
    resolved_prompt = Path(prompt_path).expanduser().resolve()
    resolved_lock = Path(lock_path).expanduser().resolve()
    _atomic_write(resolved_prompt, prompt_bytes)
    _atomic_write(resolved_lock, json.dumps(lock, ensure_ascii=False, indent=2).encode("utf-8"))
    return {
        "plan_id": plan_id,
        "prompt_path": resolved_prompt,
        "lock_path": resolved_lock,
        "prompt_chars": len(prompt),
    }


def verify_lock(lock_path: str | Path, prompt_path: str | Path, image_args: Sequence[str]) -> str:
    lock = _read_json(lock_path)
    if lock.get("lock_version") != 1:
        raise PlanValidationError("计划锁版本不受支持。")
    plan_id = lock.get("plan_id")
    if not isinstance(plan_id, str) or not plan_id:
        raise PlanValidationError("计划锁缺少 plan_id。")
    prompt = Path(prompt_path).expanduser().resolve()
    if not prompt.is_file():
        raise PlanValidationError(f"提示词文件不存在：{prompt}")
    if _sha256_file(prompt) != lock.get("prompt_sha256"):
        raise PlanValidationError("提示词已在计划编译后发生变化，旧确认已失效。")
    images = _validate_image_paths(image_args)
    records = lock.get("images")
    if not isinstance(records, list) or len(records) != len(images):
        raise PlanValidationError("图片数量或顺序与已确认计划不一致。")
    for index, (path, record) in enumerate(zip(images, records), start=1):
        if not isinstance(record, dict):
            raise PlanValidationError("计划锁中的图片记录无效。")
        if record.get("index") != index or record.get("size") != path.stat().st_size or record.get("sha256") != _sha256_file(path):
            raise PlanValidationError(f"Image {index} 已变化或顺序不一致，旧确认已失效。")
    return plan_id


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="校验商品视频导演计划并编译最终提示词。")
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate_parser = subparsers.add_parser("validate", help="校验结构化计划，不创建视频任务")
    validate_parser.add_argument("--plan-file", required=True)
    validate_parser.add_argument("--image-count", type=int, required=True)

    compile_parser = subparsers.add_parser("compile", help="编译提示词并绑定图片生成计划锁")
    compile_parser.add_argument("--plan-file", required=True)
    compile_parser.add_argument("--images", nargs="+", required=True)
    compile_parser.add_argument("--prompt-file", required=True)
    compile_parser.add_argument("--lock-file", required=True)

    verify_parser = subparsers.add_parser("verify", help="确认提示词和图片仍与计划锁一致")
    verify_parser.add_argument("--lock-file", required=True)
    verify_parser.add_argument("--prompt-file", required=True)
    verify_parser.add_argument("--images", nargs="+", required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            plan = _read_json(args.plan_file)
            validate_plan(plan, args.image_count)
            emit("PLAN_QA", "pass")
        elif args.command == "compile":
            result = compile_artifacts(args.plan_file, args.images, args.prompt_file, args.lock_file)
            emit("PLAN_QA", "pass")
            emit("PLAN_ID", result["plan_id"])
            emit("PROMPT_CHARS", result["prompt_chars"])
            prompt_chars = int(result["prompt_chars"])
            emit("PROMPT_QA", "pass" if prompt_chars >= RECOMMENDED_MIN_PROMPT_CHARS else "warning")
            if prompt_chars < RECOMMENDED_MIN_PROMPT_CHARS:
                emit(
                    "PROMPT_WARNING",
                    f"提示词少于建议下限 {RECOMMENDED_MIN_PROMPT_CHARS}，请确认商品锚点和镜头指令已足够具体",
                )
            emit(
                "PROMPT_BUDGET",
                f"{MIN_PROMPT_CHARS} min, {RECOMMENDED_MIN_PROMPT_CHARS}-{TARGET_PROMPT_CHARS} target, {MAX_PROMPT_CHARS} max",
            )
            emit("PROMPT_PATH", result["prompt_path"])
            emit("PLAN_LOCK", result["lock_path"])
        elif args.command == "verify":
            plan_id = verify_lock(args.lock_file, args.prompt_file, args.images)
            emit("PLAN_LOCK", "valid")
            emit("PLAN_ID", plan_id)
        return 0
    except PlanValidationError as exc:
        print(f"ERROR={exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
