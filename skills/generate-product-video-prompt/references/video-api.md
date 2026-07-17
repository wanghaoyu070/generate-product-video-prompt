# google_omni 视频 API 执行规范

## 固定配置

- 创建任务：`POST https://api.wuyinkeji.com/api/async/video_google_omni`
- 查询任务：`GET https://api.wuyinkeji.com/api/async/detail`
- 密钥：优先读取环境变量 `WUYINKEJI_API_KEY`；否则 macOS 读取钥匙串服务 `codex.wuyinkeji.google-omni`，Windows 使用当前用户 DPAPI 解密 `%APPDATA%\generate-product-video-prompt\api-key.dpapi`。
- 创建任务固定参数：`size=1080x1920`、`duration=10`。
- `images` 是最多 7 个公网 HTTPS 图片 URL，以英文逗号连接。
- 创建任务前必须通过 `plan_video.py verify` 验证计划锁；提示词、图片内容、数量或顺序与计划锁不一致时不得提交。
- API 提示词必须由 schema v2 计划的 `delivery_brief` 编译，不得超过 2400 字符；`generate_video.py` 在收费提交前会再次拒绝超限文本。
- 请求同时在 URL 查询参数 `key` 和请求头 `Authorization` 中携带密钥。

## 创建任务

请求 JSON：

```json
{
  "prompt": "已确认的完整提示词",
  "size": "1080x1920",
  "images": "https://example/1.jpg,https://example/2.jpg",
  "duration": "10"
}
```

`prompt` 必须是 `plan_video.py compile` 根据通过审片的结构化计划生成的紧凑文件内容；`images` 顺序必须与计划中的 `Image N` 和计划锁一致。执行时输出 `PROMPT_CHARS`。只有业务响应 `code` 为 `200` 且 `data.id` 为非空字符串时才视为创建成功。取得 ID 后立即输出 `TASK_ID=<id>`。创建请求不得自动重试，因为响应丢失时重试可能创建第二个收费任务。

## 查询任务

使用创建接口返回的 ID 调用查询接口，参数名为 `id`。状态值：

- `0`：初始化；继续等待。
- `1`：生成中；继续等待。
- `2`：成功；提取结果中的视频 URL。
- `3`：失败；输出 `data.message` 并停止。

任务进入 `3` 时额外输出 `FAILURE_STAGE=provider-generation`；供应商返回时间字段时，同时输出 `PROVIDER_CREATED_AT` 和 `PROVIDER_UPDATED_AT`，便于携带任务 ID 查询上游日志。

默认每 5 秒查询一次，最长等待 30 分钟。查询网络错误可以有限重试，但不得因此重新创建任务。

## 图片临时传输

四项 `TENCENT_COS_REGION`、`TENCENT_COS_SECRET_ID`、`TENCENT_COS_SECRET_KEY`、`TENCENT_COS_BUCKET` 全部存在时，优先使用腾讯 COS。根据腾讯 COS XML API 的 HMAC-SHA1 规范为 PUT 和 DELETE 生成短期签名请求，上传到 `generate-product-video-prompt/<随机UUID>/image_NN.<扩展名>`，并通过对象级 `x-cos-acl: public-read` 仅公开这些临时对象。提交给视频接口的是不带签名参数的纯 HTTPS URL。逐张验证匿名公网可读后再创建任务；Bucket 本身保持私有。任务成功、失败、超时或中断后逐个删除临时对象；清理失败只输出通用告警，不得记录密钥、Bucket、对象签名或完整 URL。详细配置见 [tencent-cos.md](tencent-cos.md)。

未设置任何 COS 环境变量时使用 Cloudflare：把本次图片复制到独立临时目录并改用安全的顺序文件名，只通过绑定到 `127.0.0.1` 的临时 HTTP 服务提供。优先使用系统已有的 `cloudflared`；如果没有，从 Cloudflare 官方 GitHub Release 自动下载匹配当前 macOS/Windows 和 CPU 架构的版本，运行版本校验后缓存到 macOS `~/Library/Caches/generate-product-video-prompt/bin` 或 Windows `%LOCALAPPDATA%\generate-product-video-prompt\bin`。使用 Cloudflare Quick Tunnel 生成临时 HTTPS 地址，并显式传入空配置，避免继承用户目录中的固定 ingress 规则。逐张验证公网可读后再创建任务。隧道必须保持到任务完成，并在成功、失败、超时、中断时关闭；临时目录随后删除。

COS 变量只设置一部分属于配置错误，预检必须停止，不得静默回退 Cloudflare。

## 下载与恢复

成功响应优先从 `video_url`、`video`、`url`、`urls`、`output`、`result` 字段递归提取 HTTP(S) 视频地址，并排除明显图片地址。macOS 使用用户桌面，Windows 通过 Known Folder API 获取桌面位置（包括 OneDrive 或重定向桌面）。下载到桌面 `.part` 临时文件；若系统已有 `ffprobe`，验证可解码且时长大于 0，否则用内置的 MP4/MOV/WebM/MKV/AVI 容器特征校验。校验后再原子重命名为 `商品视频_YYYYMMDD_HHMMSS.<扩展名>`。

## 音频质量检查

音频检查永远不阻止成片交付，不修改原音轨，不自动重新创建任务。脚本输出 `AUDIO_TRACK`、`AUDIO_DURATION`、`AUDIO_QA` 和 `AUDIO_WARNING`。

- 系统已有 `ffmpeg` 时，将第一条音轨解码为 16 kHz 单声道 PCM，计算每一整秒的 RMS 和整体峰值。
- 任一条件触发 `AUDIO_QA=warning`：无音轨；音轨短于 9.8 秒；任一整秒低于 -40 dBFS；相邻秒响度差超过 12 dB；前 6 秒与后 4 秒平均响度差超过 8 dB；峰值高于 -0.1 dBFS。
- 只有 `ffprobe` 时，检查音轨起点、时长和声道数，并输出 `AUDIO_QA=skipped` 说明未执行逐秒响度检测。
- 两者都没有时，只检查 MP4/MOV、WebM/MKV 或 AVI 容器中的音轨标记；识别到音轨时输出 `AUDIO_QA=skipped`，没有音轨标记时输出 `AUDIO_QA=warning`。

超时或中断时保留并报告任务 ID。恢复只允许查询与下载，不得调用创建接口。
