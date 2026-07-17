#!/usr/bin/env python3

from __future__ import annotations

import argparse
from array import array
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
from urllib.parse import parse_qs, urlparse


SCRIPT_PATH = Path(__file__).with_name("generate_video.py")
PROMPT_SPEC_PATH = SCRIPT_PATH.parent.parent / "references" / "video-prompt-spec.md"
SPEC = importlib.util.spec_from_file_location("generate_video", SCRIPT_PATH)
assert SPEC and SPEC.loader
gv = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(gv)


class MockHandler(gv.http.server.BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    @property
    def state(self) -> dict:
        return self.server.state  # type: ignore[attr-defined]

    def send_json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/submit":
            self.send_error(404)
            return
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length).decode("utf-8"))
        self.state["submit_count"] += 1
        self.state["submit_payload"] = payload
        self.state["submit_authorization"] = self.headers.get("Authorization")
        self.state["submit_query"] = parse_qs(urlparse(self.path).query)
        self.send_json(self.state["submit_response"])

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/detail":
            self.state["detail_count"] += 1
            responses = self.state["detail_responses"]
            index = min(self.state["detail_count"] - 1, len(responses) - 1)
            self.send_json(responses[index])
            return
        if parsed.path == "/video.mp4":
            body = self.state["video_bytes"]
            self.send_response(200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        self.send_error(404)


class FixedDateTime(dt.datetime):
    @classmethod
    def now(cls, tz=None):
        return cls(2026, 7, 16, 20, 30, 45, tzinfo=tz)


class GenerateVideoTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.temp = tempfile.TemporaryDirectory(prefix="generate-video-tests-")
        cls.root = Path(cls.temp.name)
        fixture_video = (
            b"\x00\x00\x00\x18ftypisom"
            + (b"\x00" * 1024)
            + b"mdat"
            + (b"\x00" * 1024)
        )

        cls.state = {
            "submit_count": 0,
            "submit_payload": None,
            "submit_authorization": None,
            "submit_query": {},
            "submit_response": {"code": 200, "msg": "成功", "data": {"id": "video_test"}},
            "detail_count": 0,
            "detail_responses": [],
            "video_bytes": fixture_video,
        }
        cls.server = gv.http.server.ThreadingHTTPServer(("127.0.0.1", 0), MockHandler)
        cls.server.state = cls.state
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base_url = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        cls.temp.cleanup()

    def setUp(self) -> None:
        self.state.update(
            {
                "submit_count": 0,
                "submit_payload": None,
                "submit_authorization": None,
                "submit_query": {},
                "submit_response": {"code": 200, "msg": "成功", "data": {"id": "video_test"}},
                "detail_count": 0,
                "detail_responses": [
                    {"code": 200, "msg": "成功", "data": {"status": 2, "video_url": f"{self.base_url}/video.mp4"}}
                ],
            }
        )

    def test_validate_images_and_limit(self) -> None:
        image = self.root / "image.jpg"
        image.write_bytes(b"image")
        self.assertEqual(gv.validate_images([str(image), str(image)]), [image.resolve()])
        with self.assertRaisesRegex(gv.VideoGenerationError, "1～7"):
            gv.validate_images([])
        with self.assertRaisesRegex(gv.VideoGenerationError, "1～7"):
            gv.validate_images([str(image)] * 8)

    def test_read_prompt_requires_utf8_content_and_prefix(self) -> None:
        prompt = self.root / "prompt.txt"
        prompt.write_text(gv.PROMPT_PREFIX + "测试", encoding="utf-8")
        self.assertEqual(gv.read_prompt(str(prompt)), gv.PROMPT_PREFIX + "测试")
        prompt.write_text("错误开头", encoding="utf-8")
        with self.assertRaisesRegex(gv.VideoGenerationError, "固定开头"):
            gv.read_prompt(str(prompt))

        prompt.write_text(
            gv.PROMPT_PREFIX + "商品镜头" * gv.MAX_PROMPT_CHARS,
            encoding="utf-8",
        )
        with self.assertRaisesRegex(gv.VideoGenerationError, "超过执行安全上限"):
            gv.read_prompt(str(prompt))

    def test_prompt_spec_requires_dynamic_agentic_storyboard(self) -> None:
        spec = PROMPT_SPEC_PATH.read_text(encoding="utf-8")
        self.assertIn("背景音乐必须从 0.0 秒立即开始", spec)
        self.assertIn("规划 4～5 个镜头", spec)
        self.assertIn("每个镜头至少 1.2 秒", spec)
        self.assertIn("静态开始画面", spec)
        self.assertIn("静态结束画面", spec)
        self.assertNotIn("0.0～0.7 秒", spec)

    def test_plan_lock_verification_reports_plan_id(self) -> None:
        completed = gv.subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="PLAN_LOCK=valid\nPLAN_ID=plan-test-123\n",
            stderr="",
        )
        with mock.patch.object(gv.subprocess, "run", return_value=completed) as run:
            plan_id = gv.verify_plan_lock_file(
                "plan.lock.json",
                "prompt.txt",
                ["image.jpg"],
            )
        self.assertEqual(plan_id, "plan-test-123")
        command = run.call_args.args[0]
        self.assertIn("plan_video.py", command[1])
        self.assertIn("verify", command)

    def test_plan_lock_failure_stops_before_preflight(self) -> None:
        prompt = self.root / "locked-prompt.txt"
        prompt.write_text(gv.PROMPT_PREFIX + "测试", encoding="utf-8")
        args = argparse.Namespace(
            confirmation=gv.CONFIRMATION_PHRASE,
            prompt_file=str(prompt),
            plan_lock="missing.lock.json",
            images=[str(self.root / "image.jpg")],
            output_dir=str(self.root),
        )
        with mock.patch.object(
            gv, "verify_plan_lock_file", side_effect=gv.VideoGenerationError("旧确认已失效")
        ), mock.patch.object(gv, "run_preflight") as preflight:
            with self.assertRaisesRegex(gv.VideoGenerationError, "旧确认已失效"):
                gv.execute(args)
        preflight.assert_not_called()

    def test_windows_dpapi_key_configuration_and_resolution(self) -> None:
        secret_path = self.root / "windows" / "api-key.dpapi"
        with mock.patch.object(gv.platform, "system", return_value="Windows"), mock.patch.object(
            gv, "_windows_secret_path", return_value=secret_path
        ), mock.patch.object(gv, "_windows_dpapi_protect", return_value=b"encrypted"):
            source = gv.configure_api_key("windows-test-key")
        self.assertEqual(source, "windows-dpapi")
        self.assertEqual(secret_path.read_bytes(), b"encrypted")

        with mock.patch.dict(os.environ, {"WUYINKEJI_API_KEY": ""}), mock.patch.object(
            gv.platform, "system", return_value="Windows"
        ), mock.patch.object(gv, "_windows_secret_path", return_value=secret_path), mock.patch.object(
            gv, "_windows_dpapi_unprotect", return_value=b"windows-test-key"
        ):
            key, key_source = gv.resolve_api_key()
        self.assertEqual(key, "windows-test-key")
        self.assertEqual(key_source, "windows-dpapi")

    def test_cos_settings_are_optional_but_must_be_complete(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(gv.resolve_cos_settings())

        with mock.patch.dict(
            os.environ,
            {"TENCENT_COS_REGION": "ap-test"},
            clear=True,
        ):
            with self.assertRaisesRegex(gv.VideoGenerationError, "配置不完整"):
                gv.resolve_cos_settings()

        configured = {
            "TENCENT_COS_REGION": "ap-test",
            "TENCENT_COS_SECRET_ID": "test-id",
            "TENCENT_COS_SECRET_KEY": "test-secret",
            "TENCENT_COS_BUCKET": "test-bucket-123",
        }
        with mock.patch.dict(os.environ, configured, clear=True):
            settings = gv.resolve_cos_settings()
        self.assertEqual(settings.region, "ap-test")
        self.assertEqual(settings.bucket, "test-bucket-123")

    def test_cos_signed_url_uses_short_lived_sha1_authorization(self) -> None:
        settings = gv.CosSettings("ap-test", "test-id", "test-secret", "bucket-123")
        url = gv._cos_signed_url(
            settings,
            "generate-product-video-prompt/run/image_01.png",
            "PUT",
            now=1_700_000_000,
            signed_headers={"x-cos-acl": "public-read"},
        )
        parsed = urlparse(url)
        query = parse_qs(parsed.query, keep_blank_values=True)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "bucket-123.cos.ap-test.myqcloud.com")
        self.assertEqual(query["q-ak"], ["test-id"])
        self.assertEqual(query["q-sign-time"], ["1699999940;1700000900"])
        self.assertEqual(query["q-header-list"], ["host;x-cos-acl"])
        self.assertEqual(len(query["q-signature"][0]), 40)
        self.assertNotIn("test-secret", url)

    def test_cos_public_object_url_has_no_signature_query(self) -> None:
        settings = gv.CosSettings("ap-test", "test-id", "test-secret", "bucket-123")
        url = gv._cos_public_object_url(
            settings,
            "generate-product-video-prompt/run/image 01.png",
        )
        parsed = urlparse(url)
        self.assertEqual(parsed.scheme, "https")
        self.assertEqual(parsed.netloc, "bucket-123.cos.ap-test.myqcloud.com")
        self.assertEqual(parsed.path, "/generate-product-video-prompt/run/image%2001.png")
        self.assertEqual(parsed.query, "")

    def test_cos_upload_uses_temporary_public_read_and_cleans_objects(self) -> None:
        image = self.root / "cos-image.png"
        image.write_bytes(b"png-test")
        settings = gv.CosSettings("ap-test", "test-id", "test-secret", "bucket-123")
        completed = gv.subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        def signed_url(_settings, _key, method, **_kwargs):
            return f"https://cos.example.test/{method.lower()}?token=test"

        with mock.patch.object(gv, "_cos_signed_url", side_effect=signed_url), mock.patch.object(
            gv,
            "_cos_public_object_url",
            return_value="https://cos.example.test/public/image.png",
        ), mock.patch.object(
            gv, "_cos_curl", return_value=completed
        ) as cos_curl, mock.patch.object(gv, "_verify_public_url") as verify:
            with gv.temporary_cos_images([image], settings) as urls:
                self.assertEqual(
                    urls,
                    ["https://cos.example.test/public/image.png"],
                )

        self.assertEqual(cos_curl.call_count, 2)
        self.assertEqual(cos_curl.call_args_list[0].args[:2], ("PUT", "https://cos.example.test/put?token=test"))
        self.assertEqual(cos_curl.call_args_list[0].kwargs["source"], image)
        self.assertEqual(cos_curl.call_args_list[0].kwargs["content_type"], "image/png")
        self.assertEqual(
            cos_curl.call_args_list[0].kwargs["headers"],
            {"x-cos-acl": "public-read"},
        )
        self.assertEqual(cos_curl.call_args_list[1].args[:2], ("DELETE", "https://cos.example.test/delete?token=test"))
        self.assertEqual(verify.call_args.args[0], urls[0])
        self.assertNotIn("?", urls[0])

    def test_cos_curl_sends_public_read_header(self) -> None:
        completed = gv.subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
        with mock.patch.object(gv.subprocess, "run", return_value=completed) as run:
            gv._cos_curl(
                "PUT",
                "https://cos.example.test/upload?token=test",
                source=self.root / "cos-image.png",
                content_type="image/png",
                headers={"x-cos-acl": "public-read"},
            )
        command = run.call_args.args[0]
        self.assertIn("x-cos-acl: public-read", command)

    def test_preflight_prefers_cos_without_cloudflared(self) -> None:
        image = self.root / "cos-preflight.jpg"
        image.write_bytes(b"image")
        output = self.root / "cos-output"
        output.mkdir(exist_ok=True)
        settings = gv.CosSettings("ap-test", "test-id", "test-secret", "bucket-123")
        with mock.patch.object(gv, "require_commands"), mock.patch.object(
            gv, "resolve_api_key", return_value=("video-key", "test")
        ), mock.patch.object(gv, "resolve_cos_settings", return_value=settings), mock.patch.object(
            gv, "ensure_cloudflared"
        ) as cloudflared:
            images, output_dir, api_key, backend = gv.run_preflight(
                [str(image)], str(output), announce=False
            )
        self.assertEqual(images, [image.resolve()])
        self.assertEqual(output_dir, output.resolve())
        self.assertEqual(api_key, "video-key")
        self.assertEqual(backend.name, "tencent-cos")
        cloudflared.assert_not_called()

    @unittest.skipUnless(gv.platform.system() == "Windows", "Windows-only DPAPI test")
    def test_real_windows_dpapi_round_trip(self) -> None:
        secret_path = self.root / "real-windows-dpapi" / "api-key.dpapi"
        with mock.patch.object(gv, "_windows_secret_path", return_value=secret_path):
            gv.configure_api_key("windows-ci-key")
            with mock.patch.dict(os.environ, {"WUYINKEJI_API_KEY": ""}):
                key, key_source = gv.resolve_api_key()
        self.assertEqual(key, "windows-ci-key")
        self.assertEqual(key_source, "windows-dpapi")
        self.assertNotIn(b"windows-ci-key", secret_path.read_bytes())

    def test_windows_desktop_known_folder_and_fallback(self) -> None:
        known_desktop = self.root / "KnownDesktop"
        with mock.patch.object(gv.platform, "system", return_value="Windows"), mock.patch.object(
            gv, "_windows_desktop_dir", return_value=known_desktop
        ):
            self.assertEqual(gv.default_output_dir(), known_desktop)

        fallback_profile = self.root / "WindowsProfile"
        with mock.patch.object(gv.platform, "system", return_value="Windows"), mock.patch.object(
            gv, "_windows_desktop_dir", side_effect=OSError("missing")
        ), mock.patch.dict(os.environ, {"USERPROFILE": str(fallback_profile)}):
            self.assertEqual(gv.default_output_dir(), fallback_profile / "Desktop")

    @unittest.skipUnless(gv.platform.system() == "Windows", "Windows-only known-folder test")
    def test_real_windows_desktop_known_folder(self) -> None:
        desktop = gv._windows_desktop_dir()
        self.assertTrue(desktop.is_absolute())

    def test_cloudflared_process_controls_are_cross_platform(self) -> None:
        self.assertEqual(gv._cloudflared_popen_kwargs("Darwin"), {"start_new_session": True})
        self.assertIn("creationflags", gv._cloudflared_popen_kwargs("Windows"))

        process = mock.Mock()
        process.poll.return_value = None
        gv._stop_cloudflared(process, "Windows")
        process.terminate.assert_called_once_with()
        process.wait.assert_called_once_with(timeout=5)

    def test_cloudflared_asset_mapping(self) -> None:
        self.assertEqual(
            gv._cloudflared_asset_name("Darwin", "arm64"),
            "cloudflared-darwin-arm64.tgz",
        )
        self.assertEqual(
            gv._cloudflared_asset_name("Windows", "AMD64"),
            "cloudflared-windows-amd64.exe",
        )
        self.assertEqual(
            gv._cloudflared_asset_name("Windows", "ARM64"),
            "cloudflared-windows-amd64.exe",
        )
        with self.assertRaisesRegex(gv.VideoGenerationError, "处理器架构"):
            gv._cloudflared_asset_name("Windows", "mips")

    def test_cloudflared_uses_cache_or_bootstraps_once(self) -> None:
        cached = self.root / "dependencies" / "cloudflared"
        with mock.patch.object(gv.shutil, "which", return_value=None), mock.patch.object(
            gv, "_cached_cloudflared_path", return_value=cached
        ), mock.patch.object(gv, "_cloudflared_works", return_value=True), mock.patch.object(
            gv, "_download_cloudflared"
        ) as download:
            path, source = gv.ensure_cloudflared()
        self.assertEqual((path, source), (cached, "cache"))
        download.assert_not_called()

        with mock.patch.object(gv.shutil, "which", return_value=None), mock.patch.object(
            gv, "_cached_cloudflared_path", return_value=cached
        ), mock.patch.object(gv, "_cloudflared_works", side_effect=[False, True]), mock.patch.object(
            gv, "_download_cloudflared"
        ) as download:
            path, source = gv.ensure_cloudflared()
        self.assertEqual((path, source), (cached, "downloaded"))
        download.assert_called_once_with(cached)

    def test_builtin_video_signature_validation(self) -> None:
        video = self.root / "signature.mp4"
        video.write_bytes(self.state["video_bytes"])
        with mock.patch.object(gv.shutil, "which", return_value=None):
            self.assertIsNone(gv.validate_video_file(video))

        invalid = self.root / "invalid.mp4"
        invalid.write_bytes(b"<html>not a video</html>" * 100)
        with mock.patch.object(gv.shutil, "which", return_value=None):
            with self.assertRaisesRegex(gv.VideoGenerationError, "视频容器"):
                gv.validate_video_file(invalid)

    def _pcm(self, amplitudes: list[int], sample_rate: int = gv.AUDIO_SAMPLE_RATE) -> bytes:
        samples = array("h")
        for amplitude in amplitudes:
            samples.extend([amplitude] * sample_rate)
        return samples.tobytes()

    def test_stable_audio_metrics_pass(self) -> None:
        levels, duration, peak = gv._pcm_audio_metrics(self._pcm([3000] * 10))
        self.assertEqual(duration, 10.0)
        self.assertEqual(len(levels), 10)
        self.assertEqual(gv._evaluate_audio_metrics(levels, duration, peak), [])

    def test_audio_metrics_warn_for_quiet_front_and_late_jump(self) -> None:
        levels, duration, peak = gv._pcm_audio_metrics(
            self._pcm([100] * 6 + [6000] * 4)
        )
        warnings = " | ".join(gv._evaluate_audio_metrics(levels, duration, peak))
        self.assertIn("整秒响度", warnings)
        self.assertIn("相邻秒响度跳变", warnings)
        self.assertIn("前6秒与后4秒", warnings)

    def test_audio_metrics_warn_for_all_quiet_short_track(self) -> None:
        levels, duration, peak = gv._pcm_audio_metrics(self._pcm([100] * 9))
        warnings = " | ".join(gv._evaluate_audio_metrics(levels, duration, peak))
        self.assertIn("短于 9.8 秒", warnings)
        self.assertIn("整秒响度", warnings)

    def test_audio_analysis_dependency_fallbacks(self) -> None:
        video = self.root / "audio-fallback.mp4"
        video.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"soun" + b"\x00" * 2048)

        with mock.patch.object(gv.shutil, "which", side_effect=lambda name: None), mock.patch.object(
            gv, "_basic_audio_track_marker", return_value=True
        ):
            result = gv.analyze_audio(video)
        self.assertEqual((result.track, result.qa), ("present", "skipped"))

        def only_ffprobe(name: str) -> str | None:
            return "/test/ffprobe" if name == "ffprobe" else None

        with mock.patch.object(gv.shutil, "which", side_effect=only_ffprobe), mock.patch.object(
            gv, "_probe_audio_with_ffprobe", return_value=(True, 10.0, 0.0, 2)
        ):
            result = gv.analyze_audio(video)
        self.assertEqual((result.track, result.duration, result.qa), ("present", 10.0, "skipped"))

        with mock.patch.object(gv.shutil, "which", side_effect=only_ffprobe), mock.patch.object(
            gv, "_probe_audio_with_ffprobe", return_value=(True, 9.0, 0.5, 2)
        ):
            result = gv.analyze_audio(video)
        self.assertEqual(result.qa, "warning")
        self.assertIn("延迟到 0.500 秒", " | ".join(result.warnings))

        with mock.patch.object(gv.shutil, "which", return_value="/test/ffmpeg"), mock.patch.object(
            gv, "_decode_audio_with_ffmpeg", return_value=b""
        ):
            result = gv.analyze_audio(video)
        self.assertEqual((result.track, result.qa), ("absent", "warning"))

        with mock.patch.object(gv.shutil, "which", return_value=None), mock.patch.object(
            gv, "_basic_audio_track_marker", return_value=False
        ):
            result = gv.analyze_audio(video)
        self.assertEqual((result.track, result.qa), ("absent", "warning"))

    def test_basic_audio_track_markers(self) -> None:
        mp4 = self.root / "marker.mp4"
        mp4.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"soun" + b"\x00" * 2048)
        self.assertTrue(gv._basic_audio_track_marker(mp4))

        no_audio = self.root / "marker-no-audio.mp4"
        no_audio.write_bytes(b"\x00\x00\x00\x18ftypisom" + b"\x00" * 2048)
        self.assertFalse(gv._basic_audio_track_marker(no_audio))

    def test_submit_task_uses_fixed_payload_and_auth(self) -> None:
        task_id = gv.submit_task(
            api_key="test-key",
            prompt=gv.PROMPT_PREFIX + "测试",
            image_urls=["https://example.test/1.jpg", "https://example.test/2.jpg"],
            submit_url=f"{self.base_url}/submit",
        )
        self.assertEqual(task_id, "video_test")
        self.assertEqual(self.state["submit_count"], 1)
        self.assertEqual(self.state["submit_authorization"], "test-key")
        self.assertEqual(self.state["submit_query"], {"key": ["test-key"]})
        self.assertEqual(
            self.state["submit_payload"],
            {
                "prompt": gv.PROMPT_PREFIX + "测试",
                "size": "1080x1920",
                "images": "https://example.test/1.jpg,https://example.test/2.jpg",
                "duration": "10",
            },
        )

    def test_submit_business_error_is_not_retried(self) -> None:
        self.state["submit_response"] = {"code": 403, "msg": "请求密钥KEY不正确！", "data": None}
        with self.assertRaisesRegex(gv.VideoGenerationError, "403"):
            gv.submit_task(
                api_key="bad-key",
                prompt=gv.PROMPT_PREFIX,
                image_urls=["https://example.test/1.jpg"],
                submit_url=f"{self.base_url}/submit",
            )
        self.assertEqual(self.state["submit_count"], 1)

    def test_poll_walks_initializing_running_and_success(self) -> None:
        self.state["detail_responses"] = [
            {"code": 200, "msg": "成功", "data": {"status": 0}},
            {"code": 200, "msg": "成功", "data": {"status": 1}},
            {"code": 200, "msg": "成功", "data": {"status": 2, "video_url": f"{self.base_url}/video.mp4"}},
        ]
        result = gv.poll_task(
            api_key="test-key",
            task_id="video_test",
            detail_url=f"{self.base_url}/detail",
            poll_interval=0.01,
            timeout=2,
        )
        self.assertEqual(result["data"]["status"], 2)
        self.assertEqual(self.state["detail_count"], 3)

    def test_poll_reports_failed_task(self) -> None:
        self.state["detail_responses"] = [
            {
                "code": 200,
                "msg": "成功",
                "data": {
                    "status": 3,
                    "message": "model failed",
                    "created_at": "2026-07-17 09:18:47",
                    "updated_at": "2026-07-17 09:20:55",
                },
            }
        ]
        with mock.patch.object(gv, "emit") as emit:
            with self.assertRaisesRegex(gv.VideoGenerationError, "model failed"):
                gv.poll_task(
                    api_key="test-key",
                    task_id="video_test",
                    detail_url=f"{self.base_url}/detail",
                    poll_interval=0.01,
                    timeout=1,
                )
        emit.assert_any_call("FAILURE_STAGE", "provider-generation")
        emit.assert_any_call("PROVIDER_CREATED_AT", "2026-07-17 09:18:47")
        emit.assert_any_call("PROVIDER_UPDATED_AT", "2026-07-17 09:20:55")

    def test_poll_timeout_preserves_task_id(self) -> None:
        self.state["detail_responses"] = [{"code": 200, "msg": "成功", "data": {"status": 1}}]
        with self.assertRaisesRegex(gv.VideoGenerationError, "video_test"):
            gv.poll_task(
                api_key="test-key",
                task_id="video_test",
                detail_url=f"{self.base_url}/detail",
                poll_interval=0.01,
                timeout=0.03,
            )

    def test_extract_video_url_prefers_video_and_rejects_image(self) -> None:
        response = {
            "data": {
                "status": 2,
                "image_url": "https://example.test/preview.jpg",
                "result": {"video_url": "https://example.test/result.mp4?token=x"},
            }
        }
        self.assertEqual(gv.extract_video_url(response), "https://example.test/result.mp4?token=x")
        with self.assertRaisesRegex(gv.VideoGenerationError, "没有找到"):
            gv.extract_video_url({"data": {"status": 2, "url": "https://example.test/preview.png"}})

    def test_download_validates_video_and_avoids_overwrite(self) -> None:
        output_dir = self.root / "downloads"
        output_dir.mkdir(exist_ok=True)
        audio_warning = gv.AudioQAResult(
            track="absent",
            duration=0.0,
            qa="warning",
            warnings=("成片没有音轨",),
        )
        with mock.patch.object(gv.dt, "datetime", FixedDateTime), mock.patch.object(
            gv.shutil, "which", return_value=None
        ), mock.patch.object(gv, "analyze_audio", return_value=audio_warning) as audio_qa:
            first = gv.download_video(f"{self.base_url}/video.mp4", output_dir)
            second = gv.download_video(f"{self.base_url}/video.mp4", output_dir)
        self.assertTrue(first.is_file())
        self.assertTrue(second.is_file())
        self.assertNotEqual(first, second)
        self.assertEqual(first.name, "商品视频_20260716_203045.mp4")
        self.assertEqual(second.name, "商品视频_20260716_203045_2.mp4")
        self.assertEqual(audio_qa.call_count, 2)

    def test_resume_only_polls_and_downloads(self) -> None:
        output_dir = self.root / "resume"
        output_dir.mkdir(exist_ok=True)
        args = argparse.Namespace(
            task_id="video_resume",
            output_dir=str(output_dir),
            detail_url=f"{self.base_url}/detail",
            poll_interval=0.01,
            timeout=1,
        )
        with mock.patch.dict(os.environ, {"WUYINKEJI_API_KEY": "test-key"}), mock.patch.object(
            gv, "require_commands"
        ), mock.patch.object(gv.dt, "datetime", FixedDateTime), mock.patch.object(
            gv.shutil, "which", return_value=None
        ):
            result = gv.resume(args)
        self.assertTrue(result.is_file())
        self.assertEqual(self.state["submit_count"], 0)

    def test_wrong_confirmation_stops_before_preflight(self) -> None:
        args = argparse.Namespace(
            confirmation="开始吧",
            prompt_file="missing",
            plan_lock="missing",
            images=[],
            output_dir="missing",
        )
        with self.assertRaisesRegex(gv.VideoGenerationError, gv.CONFIRMATION_PHRASE):
            gv.execute(args)


if __name__ == "__main__":
    unittest.main(verbosity=2)
