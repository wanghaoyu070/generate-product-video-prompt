#!/usr/bin/env python3
"""Safely submit, monitor, and download a google_omni product video."""

from __future__ import annotations

import argparse
from array import array
import contextlib
import datetime as dt
import functools
import getpass
import hashlib
import hmac
import http.server
import json
import math
import mimetypes
import os
from pathlib import Path
import platform
import queue
import re
import signal
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from typing import Any, Iterator, Mapping, NamedTuple, Sequence
from urllib.parse import quote, urlencode, urlparse
import uuid


SUBMIT_URL = "https://api.wuyinkeji.com/api/async/video_google_omni"
DETAIL_URL = "https://api.wuyinkeji.com/api/async/detail"
KEYCHAIN_SERVICE = "codex.wuyinkeji.google-omni"
WINDOWS_SECRET_DIR = "generate-product-video-prompt"
WINDOWS_SECRET_FILE = "api-key.dpapi"
CONFIRMATION_PHRASE = "确认生成视频"
PROMPT_PREFIX = "请严格基于本次上传的商品参考图片进行视频生成。"
MAX_PROMPT_CHARS = 2400
MAX_IMAGES = 7
ALLOWED_IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
VIDEO_SUFFIXES = {".mp4", ".mov", ".webm", ".m4v", ".mkv"}
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".avif"}
DEFAULT_POLL_INTERVAL = 5.0
DEFAULT_TIMEOUT = 30 * 60
AUDIO_SAMPLE_RATE = 16000
AUDIO_MIN_DURATION = 9.8
AUDIO_QUIET_DBFS = -40.0
AUDIO_ADJACENT_JUMP_DB = 12.0
AUDIO_FRONT_BACK_GAP_DB = 8.0
AUDIO_CLIPPING_DBFS = -0.1
CLOUDFLARED_RELEASE_BASE = (
    "https://github.com/cloudflare/cloudflared/releases/latest/download"
)
COS_ENV_NAMES = (
    "TENCENT_COS_REGION",
    "TENCENT_COS_SECRET_ID",
    "TENCENT_COS_SECRET_KEY",
    "TENCENT_COS_BUCKET",
)
COS_KEY_PREFIX = "generate-product-video-prompt"
COS_CONTROL_URL_TTL = 15 * 60


class VideoGenerationError(RuntimeError):
    """Expected, user-facing workflow error."""


class AudioQAResult(NamedTuple):
    track: str
    duration: float | None
    qa: str
    warnings: tuple[str, ...]
    rms_levels: tuple[float, ...] = ()


class CosSettings(NamedTuple):
    region: str
    secret_id: str
    secret_key: str
    bucket: str


class UploadBackend(NamedTuple):
    name: str
    cloudflared: Path | None
    cos: CosSettings | None


def _configure_console_utf8() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            try:
                reconfigure(encoding="utf-8", errors="replace")
            except (OSError, ValueError):
                pass


_configure_console_utf8()


def emit(name: str, value: object) -> None:
    print(f"{name}={value}", flush=True)


def _macos_keychain_api_key() -> str:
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
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    key = result.stdout.strip()
    if result.returncode != 0 or not key:
        raise VideoGenerationError(
            f"钥匙串中没有服务 {KEYCHAIN_SERVICE!r} 的 API 密钥；请先运行 configure-key。"
        )
    return key


def _windows_secret_path() -> Path:
    appdata = os.environ.get("APPDATA", "").strip()
    base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    return base / WINDOWS_SECRET_DIR / WINDOWS_SECRET_FILE


def _windows_dpapi_transform(data: bytes, *, protect: bool) -> bytes:
    if platform.system() != "Windows":
        raise VideoGenerationError("Windows DPAPI 只能在 Windows 上使用。")

    import ctypes
    from ctypes import wintypes

    class DataBlob(ctypes.Structure):
        _fields_ = [
            ("cbData", wintypes.DWORD),
            ("pbData", ctypes.POINTER(ctypes.c_ubyte)),
        ]

    input_buffer = ctypes.create_string_buffer(data, len(data) + 1)
    input_blob = DataBlob(
        len(data), ctypes.cast(input_buffer, ctypes.POINTER(ctypes.c_ubyte))
    )
    output_blob = DataBlob()
    crypt32 = ctypes.WinDLL("Crypt32.dll", use_last_error=True)
    kernel32 = ctypes.WinDLL("Kernel32.dll", use_last_error=True)
    flags = 0x1  # CRYPTPROTECT_UI_FORBIDDEN

    if protect:
        function = crypt32.CryptProtectData
        function.argtypes = [
            ctypes.POINTER(DataBlob),
            wintypes.LPCWSTR,
            ctypes.POINTER(DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        arguments = (
            ctypes.byref(input_blob),
            "Codex product video API key",
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )
    else:
        function = crypt32.CryptUnprotectData
        function.argtypes = [
            ctypes.POINTER(DataBlob),
            ctypes.c_void_p,
            ctypes.POINTER(DataBlob),
            ctypes.c_void_p,
            ctypes.c_void_p,
            wintypes.DWORD,
            ctypes.POINTER(DataBlob),
        ]
        arguments = (
            ctypes.byref(input_blob),
            None,
            None,
            None,
            None,
            flags,
            ctypes.byref(output_blob),
        )

    function.restype = wintypes.BOOL
    if not function(*arguments):
        error = ctypes.get_last_error()
        raise VideoGenerationError(
            f"Windows DPAPI 操作失败：{ctypes.FormatError(error).strip()}"
        )
    try:
        return ctypes.string_at(output_blob.pbData, output_blob.cbData)
    finally:
        kernel32.LocalFree.argtypes = [ctypes.c_void_p]
        kernel32.LocalFree(ctypes.cast(output_blob.pbData, ctypes.c_void_p))


def _windows_dpapi_protect(data: bytes) -> bytes:
    return _windows_dpapi_transform(data, protect=True)


def _windows_dpapi_unprotect(data: bytes) -> bytes:
    return _windows_dpapi_transform(data, protect=False)


def configure_api_key(api_key: str | None = None) -> str:
    key = api_key if api_key is not None else getpass.getpass("Wuyinkeji API key: ")
    key = key.strip()
    if not key:
        raise VideoGenerationError("API 密钥不能为空。")

    system = platform.system()
    if system == "Darwin":
        security = shutil.which("security")
        if not security:
            raise VideoGenerationError("找不到 macOS security 命令。")
        result = subprocess.run(
            [
                security,
                "add-generic-password",
                "-U",
                "-a",
                getpass.getuser(),
                "-s",
                KEYCHAIN_SERVICE,
                "-w",
                key,
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        if result.returncode != 0:
            raise VideoGenerationError(result.stderr.strip() or "写入 macOS 钥匙串失败。")
        source = "macos-keychain"
    elif system == "Windows":
        secret_path = _windows_secret_path()
        secret_path.parent.mkdir(parents=True, exist_ok=True)
        secret_path.write_bytes(_windows_dpapi_protect(key.encode("utf-8")))
        source = "windows-dpapi"
    else:
        raise VideoGenerationError(
            "当前系统不支持持久密钥存储；请设置 WUYINKEJI_API_KEY 环境变量。"
        )
    emit("KEY_STORED", source)
    return source


def resolve_api_key() -> tuple[str, str]:
    env_key = os.environ.get("WUYINKEJI_API_KEY", "").strip()
    if env_key:
        return env_key, "environment"

    system = platform.system()
    if system == "Darwin":
        return _macos_keychain_api_key(), "macos-keychain"
    if system == "Windows":
        secret_path = _windows_secret_path()
        if not secret_path.is_file():
            raise VideoGenerationError(
                f"没有找到 Windows DPAPI 密钥文件 {secret_path}；请先运行 configure-key。"
            )
        try:
            key = _windows_dpapi_unprotect(secret_path.read_bytes()).decode("utf-8").strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise VideoGenerationError("Windows DPAPI 密钥文件无法读取或已损坏。") from exc
        if not key:
            raise VideoGenerationError("Windows DPAPI 密钥为空；请重新运行 configure-key。")
        return key, "windows-dpapi"
    raise VideoGenerationError(
        "未配置 API 密钥；请设置 WUYINKEJI_API_KEY 环境变量。"
    )


def _windows_desktop_dir() -> Path:
    if platform.system() != "Windows":
        raise VideoGenerationError("Windows 已知文件夹 API 只能在 Windows 上使用。")

    import ctypes

    class Guid(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    value = uuid.UUID("B4BFCC3A-DB2C-424C-B029-7FE99A87C641")
    guid = Guid(
        value.time_low,
        value.time_mid,
        value.time_hi_version,
        (ctypes.c_ubyte * 8)(*value.bytes[8:]),
    )
    path_pointer = ctypes.c_wchar_p()
    shell32 = ctypes.WinDLL("Shell32.dll", use_last_error=True)
    ole32 = ctypes.WinDLL("Ole32.dll", use_last_error=True)
    shell32.SHGetKnownFolderPath.argtypes = [
        ctypes.POINTER(Guid),
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.POINTER(ctypes.c_wchar_p),
    ]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    result = shell32.SHGetKnownFolderPath(
        ctypes.byref(guid), 0, None, ctypes.byref(path_pointer)
    )
    if result != 0 or not path_pointer.value:
        raise OSError(result, "SHGetKnownFolderPath failed")
    try:
        return Path(path_pointer.value)
    finally:
        ole32.CoTaskMemFree(ctypes.cast(path_pointer, ctypes.c_void_p))


def default_output_dir() -> Path:
    if platform.system() == "Windows":
        try:
            return _windows_desktop_dir()
        except (OSError, AttributeError, TypeError, ValueError, VideoGenerationError):
            profile = os.environ.get("USERPROFILE", "").strip()
            return (Path(profile) if profile else Path.home()) / "Desktop"
    return Path.home() / "Desktop"


def require_commands(commands: Sequence[str]) -> None:
    missing = [command for command in commands if not shutil.which(command)]
    if missing:
        raise VideoGenerationError("缺少必需命令：" + ", ".join(missing))


def _dependency_cache_dir(system: str | None = None) -> Path:
    current_system = system or platform.system()
    if current_system == "Windows":
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
        return base / WINDOWS_SECRET_DIR / "bin"
    if current_system == "Darwin":
        return Path.home() / "Library" / "Caches" / WINDOWS_SECRET_DIR / "bin"
    return Path.home() / ".cache" / WINDOWS_SECRET_DIR / "bin"


def _cloudflared_asset_name(
    system: str | None = None, machine: str | None = None
) -> str:
    current_system = system or platform.system()
    current_machine = (machine or platform.machine()).lower()
    if current_machine in {"arm64", "aarch64"}:
        architecture = "arm64"
    elif current_machine in {"amd64", "x86_64"}:
        architecture = "amd64"
    elif current_machine in {"x86", "i386", "i686"}:
        architecture = "386"
    else:
        raise VideoGenerationError(f"不支持的处理器架构：{current_machine or '未知'}")

    if current_system == "Darwin":
        if architecture == "386":
            raise VideoGenerationError("Cloudflare 不提供 32 位 macOS 版本。")
        return f"cloudflared-darwin-{architecture}.tgz"
    if current_system == "Windows":
        # Cloudflare does not currently publish a Windows ARM64 executable.
        # Windows 11 on ARM can run the amd64 build through x64 emulation.
        if architecture == "arm64":
            architecture = "amd64"
        return f"cloudflared-windows-{architecture}.exe"
    raise VideoGenerationError("自动配置 cloudflared 目前仅支持 macOS 和 Windows。")


def _cached_cloudflared_path(system: str | None = None) -> Path:
    current_system = system or platform.system()
    filename = "cloudflared.exe" if current_system == "Windows" else "cloudflared"
    return _dependency_cache_dir(current_system) / filename


def _cloudflared_works(path: Path) -> bool:
    if not path.is_file():
        return False
    try:
        result = subprocess.run(
            [str(path), "--version"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return result.returncode == 0


def _download_cloudflared(destination: Path) -> None:
    require_commands(["curl"])
    system = platform.system()
    asset = _cloudflared_asset_name(system, platform.machine())
    url = f"{CLOUDFLARED_RELEASE_BASE}/{asset}"
    destination.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(
        prefix="cloudflared-download-", dir=str(destination.parent)
    ) as temp_name:
        temp_dir = Path(temp_name)
        archive = temp_dir / asset
        result = subprocess.run(
            [
                "curl",
                "-L",
                "--fail",
                "--silent",
                "--show-error",
                "--retry",
                "2",
                "--connect-timeout",
                "20",
                "--max-time",
                "300",
                "--output",
                str(archive),
                url,
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        if result.returncode != 0 or not archive.is_file() or archive.stat().st_size == 0:
            detail = result.stderr.strip() or "下载文件为空。"
            raise VideoGenerationError(f"无法从 Cloudflare 官方 Release 下载依赖：{detail}")

        candidate = temp_dir / ("cloudflared.exe" if system == "Windows" else "cloudflared")
        if system == "Windows":
            shutil.copy2(archive, candidate)
        else:
            try:
                with tarfile.open(archive, "r:gz") as package:
                    member = next(
                        (
                            item
                            for item in package.getmembers()
                            if item.isfile() and Path(item.name).name == "cloudflared"
                        ),
                        None,
                    )
                    if member is None:
                        raise VideoGenerationError("Cloudflare 官方压缩包中没有 cloudflared。")
                    source = package.extractfile(member)
                    if source is None:
                        raise VideoGenerationError("无法读取 cloudflared 压缩包。")
                    with candidate.open("wb") as target:
                        shutil.copyfileobj(source, target)
            except (tarfile.TarError, OSError) as exc:
                raise VideoGenerationError(f"无法解压 cloudflared：{exc}") from exc
            candidate.chmod(0o755)

        if not _cloudflared_works(candidate):
            raise VideoGenerationError("下载的 cloudflared 无法通过版本校验。")
        os.replace(candidate, destination)
        if system != "Windows":
            destination.chmod(0o755)


def ensure_cloudflared() -> tuple[Path, str]:
    system_binary = shutil.which("cloudflared")
    if system_binary:
        system_path = Path(system_binary)
        if _cloudflared_works(system_path):
            return system_path, "system"

    cached_path = _cached_cloudflared_path()
    if _cloudflared_works(cached_path):
        return cached_path, "cache"

    _download_cloudflared(cached_path)
    if not _cloudflared_works(cached_path):
        raise VideoGenerationError("自动配置的 cloudflared 无法使用。")
    return cached_path, "downloaded"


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
    if len(prompt) > MAX_PROMPT_CHARS:
        raise VideoGenerationError(
            f"提示词为 {len(prompt)} 个字符，超过执行安全上限 {MAX_PROMPT_CHARS}；"
            "请用新版 plan_video.py 重新编译并确认。"
        )
    return prompt


def verify_plan_lock_file(lock_arg: str, prompt_arg: str, image_args: Sequence[str]) -> str:
    plan_tool = Path(__file__).with_name("plan_video.py")
    if not plan_tool.is_file():
        raise VideoGenerationError(f"缺少计划校验脚本：{plan_tool}")
    try:
        result = subprocess.run(
            [
                sys.executable,
                str(plan_tool),
                "verify",
                "--lock-file",
                str(Path(lock_arg).expanduser().resolve()),
                "--prompt-file",
                str(Path(prompt_arg).expanduser().resolve()),
                "--images",
                *image_args,
            ],
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise VideoGenerationError(f"无法验证商品视频计划锁：{exc}") from exc
    if result.returncode != 0:
        detail = result.stderr.strip() or result.stdout.strip() or "计划锁验证失败。"
        if detail.startswith("ERROR="):
            detail = detail.removeprefix("ERROR=")
        raise VideoGenerationError(detail)
    plan_id = ""
    for line in result.stdout.splitlines():
        if line.startswith("PLAN_ID="):
            plan_id = line.partition("=")[2].strip()
    if not plan_id:
        raise VideoGenerationError("计划锁验证成功但缺少 PLAN_ID。")
    emit("PLAN_LOCK", "valid")
    emit("PLAN_ID", plan_id)
    return plan_id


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
            "--fail",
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
            encoding="utf-8",
            errors="replace",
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
            emit("FAILURE_STAGE", "provider-generation")
            for field, output_name in (
                ("created_at", "PROVIDER_CREATED_AT"),
                ("updated_at", "PROVIDER_UPDATED_AT"),
            ):
                value = data.get(field)
                if value is not None and str(value).strip():
                    emit(output_name, str(value).strip())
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


def _validate_video_signature(path: Path) -> None:
    if path.stat().st_size < 1024:
        raise VideoGenerationError("下载文件过小，不是有效视频。")
    with path.open("rb") as handle:
        head = handle.read(1024 * 1024)
        if path.stat().st_size > len(head):
            handle.seek(max(path.stat().st_size - 1024 * 1024, 0))
            tail = handle.read(1024 * 1024)
        else:
            tail = b""

    sample = head + tail
    is_iso_media = len(head) >= 12 and head[4:8] == b"ftyp" and (
        b"moov" in sample or b"mdat" in sample
    )
    is_ebml = head.startswith(b"\x1aE\xdf\xa3")
    is_avi = len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI "
    if not (is_iso_media or is_ebml or is_avi):
        raise VideoGenerationError("下载文件没有可识别的视频容器特征。")


def validate_video_file(path: Path) -> float | None:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        _validate_video_signature(path)
        return None
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "json",
            str(path),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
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


def _dbfs(value: float) -> float:
    if value <= 0:
        return float("-inf")
    return 20.0 * math.log10(value)


def _pcm_audio_metrics(
    pcm: bytes, sample_rate: int = AUDIO_SAMPLE_RATE
) -> tuple[list[float], float, float]:
    if len(pcm) % 2:
        pcm = pcm[:-1]
    samples = array("h")
    samples.frombytes(pcm)
    if sys.byteorder != "little":
        samples.byteswap()
    duration = len(samples) / sample_rate
    full_seconds = len(samples) // sample_rate
    levels: list[float] = []
    for index in range(full_seconds):
        chunk = samples[index * sample_rate : (index + 1) * sample_rate]
        if not chunk:
            continue
        mean_square = sum(sample * sample for sample in chunk) / len(chunk)
        levels.append(_dbfs(math.sqrt(mean_square) / 32768.0))
    peak = max((abs(sample) for sample in samples), default=0) / 32768.0
    return levels, duration, _dbfs(peak)


def _evaluate_audio_metrics(
    levels: Sequence[float], duration: float, peak_dbfs: float
) -> list[str]:
    warnings: list[str] = []
    if duration < AUDIO_MIN_DURATION:
        warnings.append(f"音轨仅 {duration:.3f} 秒，短于 {AUDIO_MIN_DURATION:.1f} 秒")

    quiet_seconds = [index for index, level in enumerate(levels) if level < AUDIO_QUIET_DBFS]
    if quiet_seconds:
        ranges = ",".join(f"{index}～{index + 1}秒" for index in quiet_seconds)
        warnings.append(f"整秒响度低于 {AUDIO_QUIET_DBFS:.0f} dBFS：{ranges}")

    jumps = [
        index
        for index in range(1, len(levels))
        if abs(levels[index] - levels[index - 1]) > AUDIO_ADJACENT_JUMP_DB
    ]
    if jumps:
        ranges = ",".join(f"{index - 1}～{index + 1}秒" for index in jumps)
        warnings.append(f"相邻秒响度跳变超过 {AUDIO_ADJACENT_JUMP_DB:.0f} dB：{ranges}")

    if len(levels) >= 10:
        front = sum(levels[:6]) / 6
        back = sum(levels[6:10]) / 4
        gap = abs(front - back)
        if gap > AUDIO_FRONT_BACK_GAP_DB:
            warnings.append(
                f"前6秒与后4秒平均响度相差 {gap:.1f} dB，"
                f"超过 {AUDIO_FRONT_BACK_GAP_DB:.0f} dB"
            )

    if peak_dbfs > AUDIO_CLIPPING_DBFS:
        warnings.append(f"峰值 {peak_dbfs:.2f} dBFS，存在爆音风险")
    return warnings


def _decode_audio_with_ffmpeg(path: Path, ffmpeg: str) -> bytes:
    result = subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-i",
            str(path),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(AUDIO_SAMPLE_RATE),
            "-f",
            "s16le",
            "pipe:1",
        ],
        capture_output=True,
        check=False,
        timeout=120,
    )
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise VideoGenerationError(detail or "ffmpeg 无法解码音轨。")
    return result.stdout


def _probe_audio_with_ffprobe(
    path: Path, ffprobe: str
) -> tuple[bool, float | None, float | None, int | None]:
    result = subprocess.run(
        [
            ffprobe,
            "-v",
            "error",
            "-select_streams",
            "a:0",
            "-show_entries",
            "stream=start_time,duration,channels",
            "-of",
            "json",
            str(path),
        ],
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )
    if result.returncode != 0:
        return False, None, None, None
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except (AttributeError, json.JSONDecodeError):
        return False, None, None, None
    if not streams or not isinstance(streams[0], dict):
        return False, None, None, None
    stream = streams[0]
    try:
        duration = float(stream.get("duration"))
    except (TypeError, ValueError):
        duration = None
    try:
        start_time = float(stream.get("start_time"))
    except (TypeError, ValueError):
        start_time = None
    try:
        channels = int(stream.get("channels"))
    except (TypeError, ValueError):
        channels = None
    return True, duration, start_time, channels


def _basic_audio_track_marker(path: Path) -> bool:
    size = path.stat().st_size
    with path.open("rb") as handle:
        head = handle.read(2 * 1024 * 1024)
        if size > len(head):
            handle.seek(max(size - 2 * 1024 * 1024, 0))
            tail = handle.read(2 * 1024 * 1024)
        else:
            tail = b""
    sample = head + tail
    if len(head) >= 12 and head[4:8] == b"ftyp":
        return b"soun" in sample
    if head.startswith(b"\x1aE\xdf\xa3"):
        return any(marker in sample for marker in (b"A_AAC", b"A_OPUS", b"A_VORBIS"))
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"AVI ":
        return b"auds" in sample
    return False


def analyze_audio(path: Path) -> AudioQAResult:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        try:
            pcm = _decode_audio_with_ffmpeg(path, ffmpeg)
        except (OSError, subprocess.TimeoutExpired, VideoGenerationError) as exc:
            marker_present = _basic_audio_track_marker(path)
            return AudioQAResult(
                track="unknown" if marker_present else "absent",
                duration=None,
                qa="warning",
                warnings=(
                    f"无法解码音轨：{exc}"
                    if marker_present
                    else "成片没有可识别的音轨",
                ),
            )
        if not pcm:
            return AudioQAResult(
                track="absent",
                duration=0.0,
                qa="warning",
                warnings=("成片没有可解码的音轨",),
            )
        levels, duration, peak_dbfs = _pcm_audio_metrics(pcm)
        warnings = _evaluate_audio_metrics(levels, duration, peak_dbfs)
        return AudioQAResult(
            track="present",
            duration=duration,
            qa="warning" if warnings else "pass",
            warnings=tuple(warnings),
            rms_levels=tuple(levels),
        )

    ffprobe = shutil.which("ffprobe")
    if ffprobe:
        present, duration, start_time, channels = _probe_audio_with_ffprobe(path, ffprobe)
        if not present:
            return AudioQAResult(
                track="absent",
                duration=duration,
                qa="warning",
                warnings=("成片没有音轨",),
            )
        warnings: list[str] = []
        if duration is not None and duration < AUDIO_MIN_DURATION:
            warnings.append(f"音轨仅 {duration:.3f} 秒，短于 {AUDIO_MIN_DURATION:.1f} 秒")
        if start_time is not None and start_time > 0.1:
            warnings.append(f"音轨延迟到 {start_time:.3f} 秒才开始")
        if channels is not None and channels < 1:
            warnings.append("音轨声道数无效")
        warnings.append("系统未安装 ffmpeg，已跳过逐秒响度检测")
        return AudioQAResult(
            track="present",
            duration=duration,
            qa="warning" if len(warnings) > 1 else "skipped",
            warnings=tuple(warnings),
        )

    present = _basic_audio_track_marker(path)
    if not present:
        return AudioQAResult(
            track="absent",
            duration=None,
            qa="warning",
            warnings=("容器中没有识别到音轨标记",),
        )
    return AudioQAResult(
        track="present",
        duration=None,
        qa="skipped",
        warnings=("系统未安装 ffmpeg/ffprobe，仅完成容器音轨标记检查",),
    )


def emit_audio_qa(result: AudioQAResult) -> None:
    emit("AUDIO_TRACK", result.track)
    emit("AUDIO_DURATION", f"{result.duration:.3f}" if result.duration is not None else "unknown")
    emit("AUDIO_QA", result.qa)
    emit("AUDIO_WARNING", "；".join(result.warnings) if result.warnings else "none")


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
                    "--fail",
                    "--silent",
                    "--show-error",
                    "--max-time",
                    "1200",
                    "--output",
                    str(part_path),
                    url,
                ],
                text=True,
                encoding="utf-8",
                errors="replace",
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
        audio_qa = analyze_audio(part_path)
        os.replace(part_path, output_path)
        if duration is None:
            emit("VIDEO_VALIDATION", "container-signature")
        else:
            emit("VIDEO_DURATION", f"{duration:.3f}")
        emit_audio_qa(audio_qa)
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


def _verify_public_url(
    url: str,
    attempts: int = 6,
    *,
    failure_message: str = "临时图片公网验证失败",
) -> None:
    last_returncode = 0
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
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            check=False,
        )
        if result.returncode == 0:
            return
        last_returncode = result.returncode
        if attempt < attempts:
            time.sleep(min(attempt * 2, 6))
    raise VideoGenerationError(f"{failure_message}（curl {last_returncode}）。")


def _cloudflared_popen_kwargs(system: str | None = None) -> dict[str, Any]:
    current_system = system or platform.system()
    if current_system == "Windows":
        return {
            "creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        }
    return {"start_new_session": True}


def _stop_cloudflared(
    process: subprocess.Popen[str], system: str | None = None
) -> None:
    if process.poll() is not None:
        return
    current_system = system or platform.system()
    try:
        if current_system == "Windows":
            process.terminate()
        else:
            os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        if process.poll() is None:
            if current_system == "Windows":
                process.kill()
            else:
                os.killpg(process.pid, signal.SIGKILL)
            process.wait(timeout=5)


def resolve_cos_settings() -> CosSettings | None:
    values = {name: os.environ.get(name, "").strip() for name in COS_ENV_NAMES}
    configured = [name for name, value in values.items() if value]
    if not configured:
        return None
    missing = [name for name, value in values.items() if not value]
    if missing:
        raise VideoGenerationError(
            "腾讯 COS 配置不完整，缺少：" + ", ".join(missing)
        )
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", values["TENCENT_COS_REGION"]):
        raise VideoGenerationError("TENCENT_COS_REGION 格式无效。")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,62}", values["TENCENT_COS_BUCKET"]):
        raise VideoGenerationError("TENCENT_COS_BUCKET 格式无效。")
    return CosSettings(
        region=values["TENCENT_COS_REGION"],
        secret_id=values["TENCENT_COS_SECRET_ID"],
        secret_key=values["TENCENT_COS_SECRET_KEY"],
        bucket=values["TENCENT_COS_BUCKET"],
    )


def _cos_signed_url(
    settings: CosSettings,
    key: str,
    method: str,
    *,
    expires: int = COS_CONTROL_URL_TTL,
    now: int | None = None,
    signed_headers: Mapping[str, str] | None = None,
) -> str:
    timestamp = int(time.time()) if now is None else now
    key_time = f"{timestamp - 60};{timestamp + expires}"
    host = f"{settings.bucket}.cos.{settings.region}.myqcloud.com"
    pathname = quote(f"/{key}", safe="/-_.~")
    headers = {"host": host}
    if signed_headers:
        headers.update(
            {
                name.strip().lower(): value.strip()
                for name, value in signed_headers.items()
            }
        )
    header_names = sorted(headers)
    http_headers = "&".join(
        f"{quote(name, safe='-_.~')}={quote(headers[name], safe='-_.~')}"
        for name in header_names
    )
    http_string = f"{method.lower()}\n{pathname}\n\n{http_headers}\n"
    sign_key = hmac.new(
        settings.secret_key.encode("utf-8"),
        key_time.encode("utf-8"),
        hashlib.sha1,
    ).hexdigest()
    string_to_sign = (
        f"sha1\n{key_time}\n"
        f"{hashlib.sha1(http_string.encode('utf-8')).hexdigest()}\n"
    )
    signature = hmac.new(
        sign_key.encode("utf-8"),
        string_to_sign.encode("utf-8"),
        hashlib.sha1,
    ).hexdigest()
    query = urlencode(
        {
            "q-sign-algorithm": "sha1",
            "q-ak": settings.secret_id,
            "q-sign-time": key_time,
            "q-key-time": key_time,
            "q-header-list": ";".join(header_names),
            "q-url-param-list": "",
            "q-signature": signature,
        },
        quote_via=quote,
        safe="",
    )
    return f"https://{host}{pathname}?{query}"


def _cos_public_object_url(settings: CosSettings, key: str) -> str:
    host = f"{settings.bucket}.cos.{settings.region}.myqcloud.com"
    pathname = quote(f"/{key}", safe="/-_.~")
    return f"https://{host}{pathname}"


def _cos_curl(
    method: str,
    url: str,
    *,
    source: Path | None = None,
    content_type: str | None = None,
    headers: Mapping[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    command = [
        "curl",
        "--request",
        method,
        "--fail",
        "--silent",
        "--show-error",
        "--max-time",
        "120",
    ]
    if source is not None:
        command.extend(["--upload-file", str(source)])
    if content_type is not None:
        command.extend(["--header", f"Content-Type: {content_type}"])
    if headers:
        for name, value in sorted(headers.items()):
            command.extend(["--header", f"{name}: {value}"])
    command.append(url)
    return subprocess.run(
        command,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
        check=False,
    )


@contextlib.contextmanager
def temporary_cos_images(
    images: Sequence[Path], settings: CosSettings
) -> Iterator[list[str]]:
    namespace = f"{COS_KEY_PREFIX}/{uuid.uuid4().hex}"
    uploaded_keys: list[str] = []
    urls: list[str] = []
    cleanup_errors = 0
    try:
        for index, source in enumerate(images, start=1):
            key = f"{namespace}/image_{index:02d}{source.suffix.lower()}"
            content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
            public_read_headers = {"x-cos-acl": "public-read"}
            uploaded_keys.append(key)
            upload_url = _cos_signed_url(
                settings,
                key,
                "PUT",
                signed_headers=public_read_headers,
            )
            upload = _cos_curl(
                "PUT",
                upload_url,
                source=source,
                content_type=content_type,
                headers=public_read_headers,
            )
            if upload.returncode != 0:
                raise VideoGenerationError(
                    f"腾讯 COS 临时图片上传失败（curl {upload.returncode}）。"
                )
            public_url = _cos_public_object_url(settings, key)
            _verify_public_url(
                public_url,
                failure_message=(
                    "COS 临时对象无法匿名读取；请允许对象级 public-read "
                    "并检查 Bucket 是否阻止公共访问"
                ),
            )
            urls.append(public_url)
        emit("IMAGE_UPLOAD_BACKEND", "tencent-cos")
        emit("IMAGE_ACCESS", "temporary-public-read")
        emit("IMAGE_UPLOAD", "ready")
        yield urls
    except VideoGenerationError:
        raise
    except Exception as exc:
        raise VideoGenerationError(f"腾讯 COS 临时图片上传失败：{exc}") from exc
    finally:
        for key in reversed(uploaded_keys):
            delete_url = _cos_signed_url(settings, key, "DELETE")
            if _cos_curl("DELETE", delete_url).returncode != 0:
                cleanup_errors += 1
        if cleanup_errors:
            emit("IMAGE_CLEANUP", "warning")
            emit("IMAGE_CLEANUP_WARNING", "COS 临时对象删除失败，请在存储桶中检查临时前缀。")
        else:
            emit("IMAGE_CLEANUP", "ok")


@contextlib.contextmanager
def temporary_cloudflare_images(
    images: Sequence[Path], cloudflared: Path | None = None
) -> Iterator[list[str]]:
    cloudflared_path = cloudflared or ensure_cloudflared()[0]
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
                    str(cloudflared_path),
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
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                **_cloudflared_popen_kwargs(),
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
            if process is not None:
                _stop_cloudflared(process)
            server.shutdown()
            server.server_close()
            server_thread.join(timeout=5)
            if reader_thread is not None:
                reader_thread.join(timeout=1)
            emit("IMAGE_TUNNEL", "closed")


@contextlib.contextmanager
def temporary_public_images(
    images: Sequence[Path], backend: UploadBackend
) -> Iterator[list[str]]:
    if backend.name == "tencent-cos" and backend.cos is not None:
        with temporary_cos_images(images, backend.cos) as urls:
            yield urls
        return
    if backend.name == "cloudflare" and backend.cloudflared is not None:
        with temporary_cloudflare_images(images, backend.cloudflared) as urls:
            yield urls
        return
    raise VideoGenerationError("图片上传后端配置无效。")


def run_preflight(
    image_args: Sequence[str], output_arg: str, *, announce: bool = True
) -> tuple[list[Path], Path, str, UploadBackend]:
    require_commands(["curl"])
    images = validate_images(image_args)
    output_dir = validate_output_dir(output_arg)
    api_key, key_source = resolve_api_key()
    cos_settings = resolve_cos_settings()
    if cos_settings is not None:
        backend = UploadBackend("tencent-cos", None, cos_settings)
        cloudflared_source = None
    else:
        cloudflared, cloudflared_source = ensure_cloudflared()
        backend = UploadBackend("cloudflare", cloudflared, None)
    if announce:
        emit("PREFLIGHT_OK", 1)
        emit("IMAGE_COUNT", len(images))
        emit("OUTPUT_DIR", output_dir)
        emit("KEY_SOURCE", key_source)
        emit("IMAGE_UPLOAD_BACKEND", backend.name)
        if cloudflared_source is not None:
            emit("CLOUDFLARED_SOURCE", cloudflared_source)
    return images, output_dir, api_key, backend


def execute(args: argparse.Namespace) -> Path:
    if args.confirmation != CONFIRMATION_PHRASE:
        raise VideoGenerationError(f"必须提供精确确认口令：{CONFIRMATION_PHRASE}")
    prompt = read_prompt(args.prompt_file)
    emit("PROMPT_CHARS", len(prompt))
    verify_plan_lock_file(args.plan_lock, args.prompt_file, args.images)
    images, output_dir, api_key, backend = run_preflight(args.images, args.output_dir)
    with temporary_public_images(images, backend) as image_urls:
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
    require_commands(["curl"])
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

    subparsers.add_parser(
        "configure-key", help="安全保存 API 密钥（macOS Keychain / Windows DPAPI）"
    )

    preflight_parser = subparsers.add_parser("preflight", help="无费用预检")
    preflight_parser.add_argument("--images", nargs="+", required=True)
    preflight_parser.add_argument("--output-dir", default=str(default_output_dir()))

    execute_parser = subparsers.add_parser("execute", help="确认后创建并监控视频任务")
    execute_parser.add_argument("--prompt-file", required=True)
    execute_parser.add_argument("--plan-lock", required=True)
    execute_parser.add_argument("--images", nargs="+", required=True)
    execute_parser.add_argument("--confirmation", required=True)
    execute_parser.add_argument("--output-dir", default=str(default_output_dir()))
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
    resume_parser.add_argument("--output-dir", default=str(default_output_dir()))
    resume_parser.add_argument("--poll-interval", type=float, default=DEFAULT_POLL_INTERVAL)
    resume_parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    resume_parser.add_argument(
        "--detail-url", default=os.environ.get("WUYINKEJI_DETAIL_URL", DETAIL_URL), help=argparse.SUPPRESS
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "configure-key":
            configure_api_key()
        elif args.command == "preflight":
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
