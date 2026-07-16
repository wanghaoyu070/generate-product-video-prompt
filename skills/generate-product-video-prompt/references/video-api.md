# google_omni 视频 API 执行规范

## 固定配置

- 创建任务：`POST https://api.wuyinkeji.com/api/async/video_google_omni`
- 查询任务：`GET https://api.wuyinkeji.com/api/async/detail`
- 密钥：优先读取环境变量 `WUYINKEJI_API_KEY`；否则 macOS 读取钥匙串服务 `codex.wuyinkeji.google-omni`，Windows 使用当前用户 DPAPI 解密 `%APPDATA%\generate-product-video-prompt\api-key.dpapi`。
- 创建任务固定参数：`size=1080x1920`、`duration=10`。
- `images` 是最多 7 个公网 HTTPS 图片 URL，以英文逗号连接。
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

只有业务响应 `code` 为 `200` 且 `data.id` 为非空字符串时才视为创建成功。取得 ID 后立即输出 `TASK_ID=<id>`。创建请求不得自动重试，因为响应丢失时重试可能创建第二个收费任务。

## 查询任务

使用创建接口返回的 ID 调用查询接口，参数名为 `id`。状态值：

- `0`：初始化；继续等待。
- `1`：生成中；继续等待。
- `2`：成功；提取结果中的视频 URL。
- `3`：失败；输出 `data.message` 并停止。

默认每 5 秒查询一次，最长等待 30 分钟。查询网络错误可以有限重试，但不得因此重新创建任务。

## 图片临时传输

把本次图片复制到独立临时目录并改用安全的顺序文件名，只通过绑定到 `127.0.0.1` 的临时 HTTP 服务提供。优先使用系统已有的 `cloudflared`；如果没有，从 Cloudflare 官方 GitHub Release 自动下载匹配当前 macOS/Windows 和 CPU 架构的版本，运行版本校验后缓存到 macOS `~/Library/Caches/generate-product-video-prompt/bin` 或 Windows `%LOCALAPPDATA%\generate-product-video-prompt\bin`。使用 Cloudflare Quick Tunnel 生成临时 HTTPS 地址，并显式传入空配置，避免继承用户目录中的固定 ingress 规则。逐张验证公网可读后再创建任务。隧道必须保持到任务完成，并在成功、失败、超时、中断时关闭；临时目录随后删除。

## 下载与恢复

成功响应优先从 `video_url`、`video`、`url`、`urls`、`output`、`result` 字段递归提取 HTTP(S) 视频地址，并排除明显图片地址。macOS 使用用户桌面，Windows 通过 Known Folder API 获取桌面位置（包括 OneDrive 或重定向桌面）。下载到桌面 `.part` 临时文件；若系统已有 `ffprobe`，验证可解码且时长大于 0，否则用内置的 MP4/MOV/WebM/MKV/AVI 容器特征校验。校验后再原子重命名为 `商品视频_YYYYMMDD_HHMMSS.<扩展名>`。

超时或中断时保留并报告任务 ID。恢复只允许查询与下载，不得调用创建接口。
