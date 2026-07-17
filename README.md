# generate-product-video-prompt

一个支持 macOS 和 Windows 的轻量 Agentic 商品视频导演 Skill：根据一张或多张同款商品参考图，依次完成商品档案、创意路由、导演方案、4～5 镜头分镜、制片检查和一致性审片，再编译为固定 10 秒中文电商音视频提示词；经人工确认后调用一次视频 API，检查成片音轨并下载到用户桌面。

## 功能

- 支持服装、鞋履、箱包、饰品、数码产品和家居用品。
- 根据多张同款商品图片建立商品档案和稳定的 `Image N` 参考职责。
- 自动选择模特展示、功能演示、细节蒙太奇或静物英雄片路线。
- 先生成导演方案，再规划 4～5 个包含首帧、运动和尾帧的连续镜头。
- 用 100 分制审片检查商品还原、可执行性、连续性、参考图、音频和平台安全；低于 85 分不允许进入收费生成。
- 通过确定性脚本编译提示词并生成 `PLAN_ID`，将最新版提示词与图片内容、数量和顺序锁定。
- 完整 Agentic 计划只用于内部审片；提交视频模型时使用独立紧凑 `delivery_brief`，建议 1200～2200 字符，硬上限 2400，避免重复规划内容导致上游解析负担。
- 生成严格覆盖 `0.0～10.0` 秒的 9:16 电商视频提示词，不使用高频碎切模板。
- 默认从 `0.0` 秒开始全程播放无人声轻节奏背景音乐，并为每个镜头配置同步自然音效。
- 只有用户精确回复 `确认生成视频` 才会调用收费接口。
- 四项腾讯 COS 环境变量齐全时，优先通过随机前缀下的对象级临时公开 URL 提供参考图；任务结束后自动删除。
- 未配置 COS 时继续使用 Cloudflare Quick Tunnel，任务结束后立即关闭。
- 轮询异步任务、下载并校验视频，最后保存到桌面。
- 检查音轨是否存在、时长是否完整及前后响度是否突变；异常时保留成片并告警，不自动重新扣费生成。
- 首次使用自动下载和缓存 Cloudflare 官方 `cloudflared`，无需 Homebrew、Chocolatey 或 FFmpeg。
- 支持使用已有任务 ID 恢复查询，不重复创建收费任务。

## 仓库结构

```text
skills/
└── generate-product-video-prompt/
    ├── SKILL.md
    ├── agents/openai.yaml
    ├── references/
    └── scripts/
        ├── plan_video.py
        └── generate_video.py
```

## 安装

在 Codex 中让 `$skill-installer` 安装：

```text
Install the skill from https://github.com/wanghaoyu070/generate-product-video-prompt/tree/main/skills/generate-product-video-prompt
```

也可以使用 Codex 自带的安装脚本：

macOS：

```bash
python3 "${CODEX_HOME:-$HOME/.codex}/skills/.system/skill-installer/scripts/install-skill-from-github.py" \
  --repo wanghaoyu070/generate-product-video-prompt \
  --path skills/generate-product-video-prompt \
  --method git
```

Windows PowerShell：

```powershell
py -3 "$HOME\.codex\skills\.system\skill-installer\scripts\install-skill-from-github.py" `
  --repo wanghaoyu070/generate-product-video-prompt `
  --path skills/generate-product-video-prompt `
  --method git
```

安装完成后，该 Skill 会在下一轮 Codex 对话中可用。

## 安装后默认只需配置 API Key

默认使用 Cloudflare 时，用户安装 Skill 后唯一需要手动配置的是自己的 API Key。不需要另外安装 `cloudflared`、FFmpeg、Homebrew 或 Chocolatey。

- Skill 优先使用系统已有的 `cloudflared`；没有时，首次无费用预检会从 [Cloudflare 官方 GitHub Release](https://github.com/cloudflare/cloudflared/releases)自动下载对应 macOS/Windows 和 CPU 架构的版本，验证后缓存在用户目录。
- `ffmpeg`/`ffprobe` 是可选的：已安装 `ffmpeg` 时执行完整逐秒音频响度 QA；只有 `ffprobe` 时检查音轨元数据；两者都没有时使用 Skill 内置的容器与音轨标记检查。
- Codex 运行环境中的 Python 和 macOS/Windows 自带的 `curl` 由执行脚本自动使用，无需单独配置。

腾讯 COS 是可选上传通道，用于解决 Cloudflare 隧道被代理、公司网络或防火墙限制的问题。不配置 COS 时不会影响原有使用方式。

## 配置 API 密钥

该 Skill 使用第三方的 [google_omni 视频接口](https://api.wuyinkeji.com/doc/72)和[异步结果查询接口](https://api.wuyinkeji.com/doc/47)。请自行申请密钥并了解接口计费规则。本仓库不包含任何 API 密钥。

这是安装后唯一的配置步骤。使用 Skill 自带的交互式命令保存密钥，输入内容不会出现在终端历史中。

macOS 会写入当前用户钥匙串：

```bash
python3 "$HOME/.codex/skills/generate-product-video-prompt/scripts/generate_video.py" configure-key
```

Windows 会使用当前用户的 DPAPI 加密密钥，并保存到 `%APPDATA%\generate-product-video-prompt\api-key.dpapi`：

```powershell
py -3 "$HOME\.codex\skills\generate-product-video-prompt\scripts\generate_video.py" configure-key
```

也可以只在当前终端会话中设置环境变量：

```bash
export WUYINKEJI_API_KEY="your-api-key"
```

```powershell
$env:WUYINKEJI_API_KEY = "your-api-key"
```

不要把真实密钥提交到 Git、聊天截图或公开日志中。

## 可选：配置腾讯 COS

如果希望使用腾讯 COS 上传参考图，请在运行 Codex 的同一用户环境中设置以下四项变量。Skill 使用 Python 标准库实现腾讯云 XML API HMAC-SHA1 签名，并通过系统 `curl` 上传，不需要安装腾讯云 SDK。

```bash
export TENCENT_COS_REGION="ap-guangzhou"
export TENCENT_COS_SECRET_ID="your-secret-id"
export TENCENT_COS_SECRET_KEY="your-secret-key"
export TENCENT_COS_BUCKET="your-bucket-1250000000"
```

Windows PowerShell：

```powershell
$env:TENCENT_COS_REGION="ap-guangzhou"
$env:TENCENT_COS_SECRET_ID="your-secret-id"
$env:TENCENT_COS_SECRET_KEY="your-secret-key"
$env:TENCENT_COS_BUCKET="your-bucket-1250000000"
```

四项全部存在时预检输出 `IMAGE_UPLOAD_BACKEND=tencent-cos`；完全未配置时输出 `IMAGE_UPLOAD_BACKEND=cloudflare`。只配置一部分会停止预检，防止误用其他上传通道。建议使用只允许目标 Bucket 上传、读取和删除临时对象的最小权限子账号密钥。

Bucket 无需改为公开。Skill 仅为本次随机临时对象设置 `public-read`，向视频服务提供不带签名参数的纯 HTTPS URL，并在视频任务结束后删除。如果 Bucket 开启了“阻止公共访问”，需允许这些对象级 ACL；不得开启整个 Bucket 的公开写入或公开读写。建议对 `generate-product-video-prompt/` 前缀配置 1 天生命周期自动删除规则作为兜底。

## 使用

1. 在 Codex 中上传 1～7 张同一商品的参考图片。
2. 调用 `$generate-product-video-prompt`。Skill 会生成商品档案、创意路线、导演方案和 4～5 镜头完整分镜，完成内部审片后再编辑为紧凑 API 提示词。
3. 检查“创意方案”“分镜摘要”和“最终提示词”；可以直接要求“只修改第 3 个镜头”“不要模特”“换成室内场景”或“调整音乐风格”。
4. 每次修改都会产生新的 `PLAN_ID`，旧确认自动失效。只有确认最新版方案后，精确回复：

```text
确认生成视频
```

5. Skill 会先验证计划锁，再提交图片和编译提示词、等待异步任务，将有效视频保存到桌面并输出音频 QA 结果。如果音轨过短、过静或前后音量突变，成片仍会保留，但 Skill 会明确提示。Windows 会通过 Known Folder API 识别 OneDrive 或被重定向的桌面位置。

使用 Cloudflare 时，首次预检可能因自动下载 `cloudflared` 多等待几十秒；之后会直接使用缓存。使用腾讯 COS 时不启动 Cloudflare 隧道。

在确认之前，生成提示词和预检都不会创建收费任务。

## 隐私与费用提示

- 配置 COS 后，参考图片上传到随机临时前缀，仅这些对象在任务期间允许匿名读取；任务完成、失败或超时后删除临时对象。
- 未配置 COS 时，参考图片通过随机的 Cloudflare 临时 HTTPS 地址提供；隧道在任务完成、失败或超时后关闭。
- 视频 API 是收费服务，价格和能力以服务商当前文档为准。
- 创建任务请求不会自动重试，避免网络响应不确定时产生重复扣费。
- 本项目与 Google、腾讯云、Cloudflare 或接口服务商不存在官方隶属关系。

## 验证

macOS：

```bash
python3 skills/generate-product-video-prompt/scripts/test_generate_video.py
python3 skills/generate-product-video-prompt/scripts/test_plan_video.py
python3 "$HOME/.codex/skills/.system/skill-creator/scripts/quick_validate.py" \
  skills/generate-product-video-prompt
```

Windows PowerShell：

```powershell
py -3 skills\generate-product-video-prompt\scripts\test_generate_video.py
py -3 skills\generate-product-video-prompt\scripts\test_plan_video.py
```

自动化测试使用本地模拟接口，不会创建真实视频任务或产生费用。GitHub Actions 会在 macOS 和 Windows 上同时运行测试。

## License

[MIT](LICENSE)
