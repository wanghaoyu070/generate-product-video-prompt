#!/usr/bin/env python3

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest


SCRIPT_PATH = Path(__file__).with_name("plan_video.py")
SPEC = importlib.util.spec_from_file_location("plan_video", SCRIPT_PATH)
assert SPEC and SPEC.loader
pv = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(pv)


def sample_plan(image_count: int = 2) -> dict:
    boundaries = ((0.0, 1.5), (1.5, 3.5), (3.5, 5.5), (5.5, 8.0), (8.0, 10.0))
    return {
        "schema_version": 2,
        "product_bible": {
            "category": "宽松短袖T恤",
            "canonical_features": ["黑白两色", "宽松落肩版型", "胸前灰黑色哥特字母图案"],
            "immutable_constraints": ["不得改变胸前图案", "不得改变领口与袖型", "不得在同一件衣服上随机换色"],
            "uncertain_features": ["背面图案无法确认"],
            "image_manifest": [
                {
                    "image_index": index,
                    "role": f"第{index}种配色正面参考",
                    "evidence": "版型、颜色和胸前图案",
                }
                for index in range(1, image_count + 1)
            ],
        },
        "creative_route": "wearable_showcase",
        "director_brief": {
            "objective": "突出宽松街头版型与胸前图案",
            "audience": "年轻街头服饰消费者",
            "hook": "模特从画外自然进入",
            "scene": "干净的城市街头",
            "visual_style": "自然日光写实摄影",
            "pacing": "现代利落但不过度碎切",
            "visual_arc": "整体轮廓到图案细节再回到完整穿搭",
            "audio_arc": "轻节奏背景音乐全程连续，脚步和布料声音同步",
            "closing": "胸前图案靠近镜头并衔接开场",
        },
        "shots": [
            {
                "shot_id": index,
                "start": start,
                "end": end,
                "purpose": f"完成第{index}个商品展示目标",
                "reference_images": [1 if index % 2 else min(2, image_count)],
                "start_frame": "模特在画面中央稳定站立，商品完整可见",
                "motion": "模特自然走动并轻微整理衣摆，镜头平稳跟随",
                "end_frame": "模特停下，胸前图案和衣服轮廓清晰可见",
                "camera": "眼平中景，缓慢推近",
                "transition": "利用手臂动作自然遮挡后匹配切换",
                "audio": {
                    "music": "同一轻节奏背景音乐连续播放且响度稳定",
                    "sfx": "轻微脚步声与布料摩擦声同步动作",
                },
                "constraints": ["保持同一商品、同一模特和同一场景"],
            }
            for index, (start, end) in enumerate(boundaries, start=1)
        ],
        "delivery_brief": {
            "product_anchor": (
                "同一件宽松落肩短袖T恤，只使用参考图中可确认的黑白配色、正面轮廓与胸前灰黑哥特字母图案，"
                "保持领口、袖型、衣长、图案位置和真实布料质感"
            ),
            "scene_style": "同一干净城市街头，自然日光写实摄影，画面简洁，中性色调，人物与商品清晰可辨",
            "audio_style": "无歌词现代轻节奏音乐连续铺底，脚步和布料声轻量同步",
            "shot_instructions": [
                {
                    "shot_id": index,
                    "instruction": (
                        "首帧：同一模特在画面中央稳定站立，商品轮廓与胸前图案清晰；"
                        "动作：模特自然走动并轻微转身，镜头平稳跟随；"
                        "尾帧：模特停稳，衣服完整且图案无遮挡，商品颜色、版型、图案和人物身份不变，结束构图与下一镜头连续，光线、色调和空间方向保持统一"
                    ),
                    "audio_cue": "脚步声与轻微布料摩擦声同步",
                }
                for index in range(1, 6)
            ],
            "global_constraints": (
                "不得改色、换款、改写图案或文字；不得换脸、换装、穿模、肢体崩坏、商品悬浮、闪烁或漂移；"
                "不得生成价格、平台UI、字幕、购买按钮或额外水印；不使用粒子、液化和强闪光遮挡商品"
            ),
        },
        "global_negative_constraints": [
            "不得改变商品颜色",
            "不得改变图案或文字",
            "不得出现人物换脸",
            "不得出现肢体穿模",
            "不得生成价格、平台UI或额外水印",
        ],
        "quality_review": {
            "scores": {
                "product_fidelity": 28,
                "executability": 18,
                "continuity": 14,
                "reference_alignment": 14,
                "audio_design": 9,
                "platform_safety": 9,
            },
            "evidence": {
                "product_fidelity": "逐项对照商品档案，颜色、版型和图案均有对应约束",
                "executability": "五个镜头均不少于1.2秒且只有单场景轻动作",
                "continuity": "每个尾帧可由运动到达并能接续下一首帧",
                "reference_alignment": "每个镜头只引用承担相应配色和细节职责的图片",
                "audio_design": "音乐从0秒连续，每镜头自然音效均与动作对应",
                "platform_safety": "已禁止价格、平台UI、字幕和额外水印",
            },
            "total": 92,
            "blocking_issues": [],
            "revision_round": 1,
        },
    }


class PlanVideoTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="plan-video-tests-")
        self.root = Path(self.temp.name)
        self.images = [self.root / "black.jpg", self.root / "white.jpg"]
        for index, path in enumerate(self.images, start=1):
            path.write_bytes(f"image-{index}".encode("utf-8"))
        self.plan_path = self.root / "plan.json"
        self.prompt_path = self.root / "prompt.txt"
        self.lock_path = self.root / "plan.lock.json"

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_plan(self, plan: dict | None = None) -> dict:
        payload = plan or sample_plan()
        self.plan_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return payload

    def test_valid_plan_compiles_first_motion_last_and_audio(self) -> None:
        plan = self.write_plan()
        pv.validate_plan(plan, 2)
        prompt = pv.compile_prompt(plan)
        self.assertTrue(prompt.startswith(pv.PROMPT_PREFIX))
        self.assertIn("参考图按 Image 编号", prompt)
        self.assertIn("首帧：", prompt)
        self.assertIn("动作：", prompt)
        self.assertIn("尾帧：", prompt)
        self.assertIn("0.0～1.5 秒", prompt)
        self.assertIn("8.0～10.0 秒", prompt)
        self.assertIn("背景音乐从 0.0 秒立即开始", prompt)
        self.assertLessEqual(len(prompt), pv.MAX_PROMPT_CHARS)
        self.assertGreaterEqual(len(prompt), pv.MIN_PROMPT_CHARS)
        self.assertNotIn("商品唯一事实：", prompt)
        self.assertNotIn("不可确认且不得虚构", prompt)
        self.assertNotIn("\n", prompt)

    def test_delivery_brief_enforces_compact_execution_fields(self) -> None:
        plan = sample_plan()
        plan["delivery_brief"]["product_anchor"] = "商品" * 111
        with self.assertRaisesRegex(pv.PlanValidationError, "product_anchor.*220"):
            pv.validate_plan(plan, 2)

        plan = sample_plan()
        plan["delivery_brief"]["shot_instructions"][0]["instruction"] = "简短指令"
        with self.assertRaisesRegex(pv.PlanValidationError, "至少需要 40"):
            pv.validate_plan(plan, 2)

    def test_api_prompt_hard_limit_cannot_be_bypassed(self) -> None:
        plan = sample_plan()
        plan["delivery_brief"]["shot_instructions"] = [
            {
                "shot_id": index,
                "instruction": "首帧：" + "商品稳定" * 15 + "；动作：" + "镜头平移" * 15 + "；尾帧：" + "商品清晰" * 15,
                "audio_cue": "布料声同步",
            }
            for index in range(1, 6)
        ]
        with self.assertRaisesRegex(pv.PlanValidationError, "instruction.*190"):
            pv.validate_plan(plan, 2)

    def test_timeline_gap_and_too_many_shots_fail(self) -> None:
        plan = sample_plan()
        plan["shots"][1]["start"] = 1.7
        with self.assertRaisesRegex(pv.PlanValidationError, "连续"):
            pv.validate_plan(plan, 2)

        plan = sample_plan()
        plan["shots"].append(dict(plan["shots"][-1], shot_id=6, start=10.0, end=11.5))
        with self.assertRaisesRegex(pv.PlanValidationError, "4～5"):
            pv.validate_plan(plan, 2)

    def test_low_score_and_blocking_issue_fail(self) -> None:
        plan = sample_plan()
        plan["quality_review"]["scores"]["product_fidelity"] = 20
        plan["quality_review"]["total"] = 84
        plan["quality_review"]["blocking_issues"] = ["商品图案可能漂移"]
        with self.assertRaisesRegex(pv.PlanValidationError, "85"):
            pv.validate_plan(plan, 2)

    def test_quality_review_requires_evidence_for_every_score(self) -> None:
        plan = sample_plan()
        del plan["quality_review"]["evidence"]["continuity"]
        with self.assertRaisesRegex(pv.PlanValidationError, "evidence.continuity"):
            pv.validate_plan(plan, 2)

    def test_manifest_must_match_upload_order(self) -> None:
        plan = sample_plan()
        plan["product_bible"]["image_manifest"].pop()
        with self.assertRaisesRegex(pv.PlanValidationError, "完整覆盖"):
            pv.validate_plan(plan, 2)

    def test_compile_and_verify_lock_detects_stale_prompt(self) -> None:
        self.write_plan()
        result = pv.compile_artifacts(
            self.plan_path,
            [str(path) for path in self.images],
            self.prompt_path,
            self.lock_path,
        )
        self.assertEqual(
            pv.verify_lock(self.lock_path, self.prompt_path, [str(path) for path in self.images]),
            result["plan_id"],
        )
        self.assertEqual(result["prompt_chars"], len(self.prompt_path.read_text(encoding="utf-8")))
        self.prompt_path.write_text(self.prompt_path.read_text(encoding="utf-8") + "已修改", encoding="utf-8")
        with self.assertRaisesRegex(pv.PlanValidationError, "旧确认已失效"):
            pv.verify_lock(self.lock_path, self.prompt_path, [str(path) for path in self.images])

    def test_verify_lock_detects_changed_image_or_order(self) -> None:
        self.write_plan()
        pv.compile_artifacts(
            self.plan_path,
            [str(path) for path in self.images],
            self.prompt_path,
            self.lock_path,
        )
        self.images[0].write_bytes(b"changed")
        with self.assertRaisesRegex(pv.PlanValidationError, "Image 1"):
            pv.verify_lock(self.lock_path, self.prompt_path, [str(path) for path in self.images])

    def test_cli_validate_and_verify(self) -> None:
        self.write_plan()
        self.assertEqual(
            pv.main(["validate", "--plan-file", str(self.plan_path), "--image-count", "2"]),
            0,
        )
        self.assertEqual(
            pv.main(
                [
                    "compile",
                    "--plan-file",
                    str(self.plan_path),
                    "--images",
                    *(str(path) for path in self.images),
                    "--prompt-file",
                    str(self.prompt_path),
                    "--lock-file",
                    str(self.lock_path),
                ]
            ),
            0,
        )
        self.assertEqual(
            pv.main(
                [
                    "verify",
                    "--lock-file",
                    str(self.lock_path),
                    "--prompt-file",
                    str(self.prompt_path),
                    "--images",
                    *(str(path) for path in self.images),
                ]
            ),
            0,
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)
