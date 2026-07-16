#!/usr/bin/env python3
"""Safely submit, monitor, and download a google_omni product video."""

from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import functools
import getpass
import http.server
import json
import os
from pathlib import Path
import queue
import re
import signal
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any, Iterator, Sequence
from urllib.parse import quote, urlencode, urlparse
import uuid


SUBMIT_URL = "https://api.wuyinkeji.com/api/async/video_google_omni"
DETAIL_URL = "https://api.wuyinkeji.com/api/async/detail"
KEYCHAIN_SERVICE = "codex.wuyinkeji.google-omni"
CONFIRMATION_PHRASE = "确认生成视频"
PROMPT_PREFIX = "请严格基于本次上传的商品参考图片进行视频生成。"
MAX_IMAGES = 7
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_TIMEOUT = 30 * 60


class VideoGenerationError(RuntimeError):
    """Expected, user-facing workflow error."""


def emit(name: str, value: object) -> None:
    print(f"{name}={value}", flush=True)


def resolve_api_key() -> tuple[str, str]:
    env_key = os.environ.get("WUYINKEJI_API_KEY", "").strip()
    if env_key:
        return env_key, "environment"

    security = shutil.which("security")
    if not security:
        raise VideoGenerationError("找不到 macOS security 命令，无法读取 API 密钥。")
    result = subprocess.run(
        [
            security,
            "find-generic-password",
            "-a",
            getpass.getuser(),
            "-s",
            KEYCHAIN_SERVICE,
            "-w",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise VideoGenerationError(
            f"钥匙串中没有服务 {KEYCHAIN_SERVICE!r} 的 API 密钥。"
        )
    return key, "keychain"


def require_commands(commands: Sequence[str]) -> None:
    missing = [command for command in commands if not shutil.which(command)]
    if missing:
        raise VideoGenerationError("缺少必需命令：" + ", ".join(missing))


def validate_images(image_args: Sequence[str]) -> list[Path]:
    if not 1 <= len(image_args) <= MAX_IMAGES:
        raise VideoGenerationError(f"图片数量必须为 1～{MAX_IMAGES} 张。")

    images: list[Path] = []
    seen: set[Path] = set()
    for raw in image_args:
        path = Path(raw).expanduser().resolve()
        if path in seen:
            continue
        if not path.is_file():
            raise VideoGenerationError(f"图片不存在或不可读取：{path}")
        if path.suffix.lower() not in ALLOWED_IMAGE_SUFFIXES:
            allowed = ", ".join(sorted(ALLOWED_IMAGE_SUFFIXES))
            raise VideoGenerationError(f"不支持的图片格式：{path.suffix}；允许 {allowed}")
        if path.stat().st_size <= 0:
            raise VideoGenerationError(f"图片文件为空：{path}")
        images.append(path)
        seen.add(path)

    if not images:
        raise VideoGenerationError("没有可用的商品图片。")
    return images


def validate_output_dir(raw: str) -> Path:
    output_dir = Path(raw).expanduser().resolve()
    if not output_dir.is_dir():
        raise VideoGenerationError(f"输出目录不存在：{output_dir}")
    if not os.access(output_dir, os.W_OK):
        raise VideoGenerationError(f"输出目录不可写：{output_dir}")
    return output_dir


def read_prompt(path_arg: str) -> str:
    path = Path(path_arg).expanduser().resolve()
    if not path.is_file():
        raise VideoGenerationError(f"提示词文件不存在：{path}")
    try:
        prompt = path.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as exc:
        raise VideoGenerationError("提示词文件必须使用 UTF-8 编码。") from exc
    if not prompt:
        raise VideoGenerationError("提示词不能为空。")
    if not prompt.startswith(PROMPT_PREFIX):
        raise VideoGenerationError(f"提示词必须以固定开头 {PROMPT_PREFIX!r} 开始。")
    return prompt


def append_query(url: str, params: dict[str, str]) -> str:
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}{urlencode(params)}"


def curl_json(
    *,
    method: str,
    url: str,
    api_key: str,
    params: dict[str, str] | None = None,
    payload: dict[str, Any] | None = None,
    timeout: int = 30,
    attempts: int = 1,
) -> dict[str, Any]:
    request_url = append_query(url, {"key": api_key, **(params or {})})
    body = None if payload is None else json.dumps(payload, ensure_ascii=False)
    last_error = ""

    for attempt in range(1, attempts + 1):
        command = [
            "curl",
            "--fail-with-body",
            "--silent",
            "--show-error",
            "--max-time",
            str(timeout),
            "-X",
            method,
            request_url,
            "-H",
            f"Authorization: {api_key}",
            "-H",
            "Content-Type: application/json",
        ]
        if body is not None:
            command.extend(["--data-binary", "@-"])
        result = subprocess.run(
            command,
            input=body,
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            try:
                parsed = json.loads(result.stdout)
            except json.JSONDecodeError:
                last_error = "接口返回的不是有效 JSON。"
            else:
                if isinstance(parsed, dict):
                    return parsed
                last_error = "接口 JSON 顶层不是对象。"
        else:
            detail = (result.stderr.strip() or result.stdout.strip() or "curl 请求失败")
            last_error = detail.replace(api_key, "***")

        if attempt < attempts:
            time.sleep(min(2**attempt, 5))

    raise VideoGenerationError(last_error or "接口请求失败。")


def require_business_success(response: dict[str, Any], action: str) -> dict[str, Any]:
    try:
        code = int(response.get("code"))
    except (TypeError, ValueError):
        code = -1
    if code != 200:
        message = str(response.get("msg") or response.get("message") or "未知错误")
        raise VideoGenerationError(f"{action}失败：code={code}，{message}")
    data = response.get("data")
    if not isinstance(data, dict):
        raise VideoGenerationError(f"{action}返回缺少 data 对象。")
    return data


def submit_task(
    *,
    api_key: str,
    prompt: str,
    image_urls: Sequence[str],
    submit_url: str = SUBMIT_URL,
) -> str:
    payload = {
        "prompt": prompt,
        "size": "1080x1920",
        "images": ",".join(image_urls),
        "duration": "10",
    }
    # Deliberately one attempt: retrying an ambiguous POST can create a second paid job.
    response = curl_json(
        method="POST",
        url=submit_url,
        api_key=api_key,
        payload=payload,
        timeout=60,
        attempts=1,
    )
    data = require_business_success(response, "创建视频任务")
    task_id = str(data.get("id") or "").strip()
    if not task_id:
        raise VideoGenerationError("创建视频任务成功响应中缺少 data.id。")
    emit("TASK_ID", task_id)
    return task_id


def poll_task(
    *,
    api_key: str,
    task_id: str,
    detail_url: str = DETAIL_URL,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    if not task_id.strip():
        raise VideoGenerationError("任务 ID 不能为空。")
    deadline = time.monotonic() + timeout
    last_status: int | None = None

    while True:
        if time.monotonic() >= deadline:
            raise VideoGenerationError(f"等待视频任务超时；可使用 TASK_ID={task_id} 恢复查询。")
        response = curl_json(
            method="GET",
            url=detail_url,
            api_key=api_key,
            params={"id": task_id},
            timeout=30,
            attempts=3,
        )
        data = require_business_success(response, "查询视频任务")
        try:
            status = int(data.get("status"))
        except (TypeError, ValueError) as exc:
            raise VideoGenerationError("查询响应缺少有效的 data.status。") from exc

        if status != last_status:
            emit("STATUS", status)
            last_status = status

        if status == 2:
            return response
        if status == 3:
            message = str(data.get("message") or response.get("msg") or "生成失败")
            raise VideoGenerationError(f"视频任务失败：{message}；TASK_ID={task_id}")
        if status not in (0, 1):
            raise VideoGenerationError(f"未知任务状态 {status}；TASK_ID={task_id}")
        time.sleep(max(0.01, poll_interval))


def _walk_urls(value: Any, parent_key: str = "") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        for key, child in value.items():
            yield from _walk_urls(child, str(key).lower())
        return
    if isinstance(value, (list, tuple)):
        for child in value:
            yield from _walk_urls(child, parent_key)
        return
    if not isinstance(value, str):
        return

    stripped = value.strip()
    if stripped.startswith(("{", "[")):
        try:
            nested = json.loads(stripped)
        except json.JSONDecodeError:
            nested = None
        if nested is not None:
            yield from _walk_urls(nested, parent_key)

    for candidate in re.findall(r"https?://[^\s\"'<>]+", stripped):
        yield candidate.rstrip(",;)]}"), parent_key


def extract_video_url(response: dict[str, Any]) -> str:
    scored: list[tuple[int, str]] = []
    preferred_keys = {"video_url", "video", "url", "urls", "output", "result"}
    for candidate, parent_key in _walk_urls(response):
        suffix = Path(urlparse(candidate).path).suffix.lower()
        if suffix in IMAGE_SUFFIXES:
            continue
        score = 0
        if suffix in VIDEO_SUFFIXES:
            score += 20
        if "video" in parent_key:
            score += 10
        if parent_key in preferred_keys:
            score += 5
        if score == 0:
            score = 1
        scored.append((score, candidate))
    if not scored:
        raise VideoGenerationError("成功响应中没有找到可下载的视频 URL。")
    scored.sort(key=lambda item: item[0], reverse=True)
    return scored[0][1]


def _video_suffix(url: str) -> str:
    suffix = Path(urlparse(url).path).suffix.lower()
    return suffix if suffix in VIDEO_SUFFIXES else ".mp4"


def _unique_output_path(output_dir: Path, suffix: str) -> Path:
    timestamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = output_dir / f"商品视频_{timestamp}{suffix}"
    if not base.exists():
        return base
    index = 2
    while True:
        candidate = output_dir / f"商品视频_{timestamp}_{index}{suffix}"
        if not candidate.exists():
            return candidate
        index += 1


def validate_video_file(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        raise VideoGenerationError("下载文件无法通过 ffprobe 视频校验。")
    try:
        duration = float(json.loads(result.stdout)["format"]["duration"])
    except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise VideoGenerationError("下载文件没有可识别的视频时长。") from exc
    if duration <= 0:
        raise VideoGenerationError("下载视频时长无效。")
    return duration


def download_video(url: str, output_dir: Path, attempts: int = 3) -> Path:
    suffix = _video_suffix(url)
    output_path = _unique_output_path(output_dir, suffix)
    part_path = output_dir / f".{output_path.name}.{uuid.uuid4().hex}.part"
    last_error = ""

    try:
        for attempt in range(1, attempts + 1):
            part_path.unlink(missing_ok=True)
            result = subprocess.run(
                [
                    "curl",
                    "-L",
                    "--fail-with-body",
                    "--silent",
                    "--show-error",
                    "--max-time",
                    "1200",
                    "--output",
                    str(part_path),
                    url,
                ],
                text=True,
                capture_output=True,
                check=False,
            )
            if result.returncode == 0 and part_path.is_file() and part_path.stat().st_size > 0:
                break
            last_error = result.stderr.strip() or "视频下载失败。"
            if attempt < attempts:
                time.sleep(min(2**attempt, 5))
        else:
            raise VideoGenerationError(last_error or "视频下载失败。")

        duration = validate_video_file(part_path)
        os.replace(part_path, output_path)
        emit("VIDEO_DURATION", f"{duration:.3f}")
        emit("OUTPUT_PATH", output_path)
        return output_path
    finally:
        part_path.unlink(missing_ok=True)


class QuietStaticHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return


def _wait_for_tunnel_url(
    process: subprocess.Popen[str], output_queue: queue.Queue[str], timeout: float
) -> str:
    deadline = time.monotonic() + timeout
    recent: list[str] = []
    pattern = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
    while time.monotonic() < deadline:
        if process.poll() is not None and output_queue.empty():
            break
        try:
            line = output_queue.get(timeout=0.25)
        except queue.Empty:
            continue
        recent.append(line.strip())
        match = pattern.search(line)
        if match:
            return match.group(0)
    detail = " | ".join(item for item in recent[-5:] if item)
    raise VideoGenerationError("Cloudflare 临时隧道启动失败。" + (f" {detail}" if detail else ""))


def _verify_public_url(url: str, attempts: int = 6) -> None:
    last_error = ""
    for attempt in range(1, attempts + 1):
        result = subprocess.run(
            [
                "curl",
                "-L",
                "--fail",
                "--silent",
                "--show-error",
                "--max-time",
                "20",
                "--range",
                "0-0",
                "--output",
                os.devnull,
                url,
            ],
            text=True,
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return
        last_error = result.stderr.strip()
        if attempt < attempts:
            time.sleep(min(attempt * 2, 6))
    raise VideoGenerationError(f"临时图片公网验证失败：{last_error or url}")


@contextlib.contextmanager
def temporary_public_images(images: Sequence[Path]) -> Iterator[list[str]]:
    with tempfile.TemporaryDirectory(prefix="codex-product-video-images-") as temp_name:
        stage_dir = Path(temp_name)
        staged: list[Path] = []
        for index, source in enumerate(images, start=1):
            target = stage_dir / f"image_{index:02d}{source.suffix.lower()}"
            shutil.copy2(source, target)
            staged.append(target)

        handler = functools.partial(QuietStaticHandler, directory=str(stage_dir))
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        local_url = f"http://127.0.0.1:{server.server_address[1]}"

        process: subprocess.Popen[str] | None = None
        reader_thread: threading.Thread | None = None
        try:
            process = subprocess.Popen(
                [
                    "cloudflared",
                    "tunnel",
                    "--config",
                    os.devnull,
                    "--url",
                    local_url,
                    "--no-autoupdate",
                    "--loglevel",
                    "info",
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                bufsize=1,
                start_new_session=True,
            )
            output_queue: queue.Queue[str] = queue.Queue()

            def read_output() -> None:
                assert process is not None and process.stdout is not None
                for line in process.stdout:
                    output_queue.put(line)

            reader_thread = threading.Thread(target=read_output, daemon=True)
            reader_thread.start()
            public_base = _wait_for_tunnel_url(process, output_queue, timeout=35)
            urls = [f"{public_base}/{quote(path.name)}" for path in staged]
            for url in urls:
                _verify_public_url(url)
            emit("IMAGE_TUNNEL", "ready")
            yield urls
        finally:
            if process is not None and process.poll() is None:
                os.killpg(process.pid, signal.SIGTERM)
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                    process.wait(timeout=5)
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
            if reader_thread is not None:
                reader_thread.join(timeout=1)
            emit("IMAGE_TUNNEL", "closed")


def run_preflight(image_args: Sequence[str], output_arg: str, *, announce: bool = True) -> tuple[list[Path], Path, str]:
    require_commands(["curl", "cloudflared", "ffprobe"])
    images = validate_images(image_args)
    output_dir = validate_output_dir(output_arg)
    api_key, key_source = resolve_api_key()
    if announce:
        emit("PREFLIGHT_OK", 1)
        emit("IMAGE_COUNT", len(images))
        emit("OUTPUT_DIR", output_dir)
        emit("KEY_SOURCE", key_source)
    return images, output_dir, api_key


def execute(args: argparse.Namespace) -> Path:
    if args.confirmation != CONFIRMATION_PHRASE:
        raise VideoGenerationError(f"必须提供精确确认口令：{CONFIRMATION_PHRASE}")
    prompt = read_prompt(args.prompt_file)
    images, output_dir, api_key = run_preflight(args.images, args.output_dir)
    with temporary_public_images(images) as image_urls:
        task_id = submit_task(
            api_key=api_key,
            prompt=prompt,
            image_urls=image_urls,
            submit_url=args.submit_url,
        )
        response = poll_task(
            api_key=api_key,
            task_id=task_id,
            detail_url=args.detail_url,
            poll_interval=args.poll_interval,
            timeout=args.timeout,
        )
        video_url = extract_video_url(response)
        return download_video(video_url, output_dir)


def resume(args: argparse.Namespace) -> Path:
    require_commands(["curl", "ffprobe"])
    output_dir = validate_output_dir(args.output_dir)
    api_key, key_source = resolve_api_key()
    emit("KEY_SOURCE", key_source)
    emit("TASK_ID", args.task_id)
    response = poll_task(
        api_key=api_key,
        task_id=args.task_id,
        detail_url=args.detail_url,
        poll_interval=args.poll_interval,
        timeout=args.timeout,
    )
    return download_video(extract_video_url(response), output_dir)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="确认后生成 10 秒商品视频，并下载到桌面。"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preflight_parser = subparsers.add_parser("preflight", help="无费用预检")
    preflight_parser.add_argument("--images", nargs="+", required=True)
    preflight_parser.add_argument("--output-dir", default=str(Path.home() / "Desktop"))

    execute_parser = subparsers.add_parser("execute", help="确认后创建并监控视频任务")
    execute_parser.add_argument("--prompt-file", required=True)
    execute_parser.add_argument("--images", nargs="+", required=True)
    execute_parser.add_argument("--confirmation", required=True)
    execute_parser.add_argument("--output-dir", default=str(Path.home() / "Desktop"))
    execute_parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    execute_parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    execute_parser.add_argument(
        "--submit-url", default=os.environ.get("WUYINKEJI_SUBMIT_URL", SUBMIT_URL), help=argparse.SUPPRESS
    )
    execute_parser.add_argument(
        "--detail-url", default=os.environ.get("WUYINKEJI_DETAIL_URL", DETAIL_URL), help=argparse.SUPPRESS
    )

    resume_parser = subparsers.add_parser("resume", help="只恢复查询与下载，不创建任务")
    resume_parser.add_argument("--task-id", required=True)
    resume_parser.add_argument("--output-dir", default=str(Path.home() / "Desktop"))
    resume_parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    resume_parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    resume_parser.add_argument(
        "--detail-url", default=os.environ.get("WUYINKEJI_DETAIL_URL", DETAIL_URL), help=argparse.SUPPRESS
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "preflight":
            run_preflight(args.images, args.output_dir)
        elif args.command == "execute":
            execute(args)
        elif args.command == "resume":
            resume(args)
        else:
            raise VideoGenerationError(f"未知命令：{args.command}")
        return 0
    except KeyboardInterrupt:
        print("ERROR=操作已中断；如已输出 TASK_ID，请使用 resume 恢复查询。", file=sys.stderr)
        return 130
    except VideoGenerationError as exc:
        print(f"ERROR={exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
