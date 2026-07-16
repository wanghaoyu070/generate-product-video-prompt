# generate-product-video-prompt

一个支持 macOS 和 Windows 的 Codex 商品视频 Skill：根据一张或多张同款商品参考图生成固定 10 秒中文电商视频提示词，经人工确认后调用视频 API，并将成片下载到用户桌面。

## 功能

- 支持服装、鞋履、箱包、饰品、数码产品和家居用品。
- 根据多张同款商品图片联合还原外观与使用状态。
- 生成严格覆盖 `0.0～10.0` 秒的 9:16 电商视频提示词。
- 只有用户精确回复 `确认生成视频` 才会调用收费接口。
- 使用 Cloudflare Quick Tunnel 临时提供本地参考图，任务结束后立即关闭。
- 轮询异步任务、下载并校验视频，最后保存到桌面。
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

## 安装后只需配置 API Key

用户安装 Skill 后，唯一需要手动配置的内容是自己的 API Key。不需要另外安装 `cloudflared`、FFmpeg、Homebrew 或 Chocolatey。

- Skill 优先使用系统已有的 `cloudflared`；没有时，首次无费用预检会从 [Cloudflare 官方 GitHub Release](https://github.com/cloudflare/cloudflared/releases)自动下载对应 macOS/Windows 和 CPU 架构的版本，验证后缓存在用户目录。
- `ffprobe` 是可选的：如果系统已安装就用它检查时长；否则使用 Skill 内置的视频容器校验。
- Codex 运行环境中的 Python 和 macOS/Windows 自带的 `curl` 由执行脚本自动使用，无需单独配置。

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

## 使用

1. 在 Codex 中上传 1～7 张同一商品的参考图片。
2. 调用 `$generate-product-video-prompt` 生成 10 秒视频提示词。
3. 检查提示词；如需修改，先提出修改要求。
4. 只有确认最新版提示词后，精确回复：

```text
确认生成视频
```

5. Skill 会提交图片和提示词、等待异步任务，并将有效视频保存到桌面。Windows 会通过 Known Folder API 识别 OneDrive 或被重定向的桌面位置。

首次预检可能因自动下载 `cloudflared` 多等待几十秒；之后会直接使用缓存。

在确认之前，生成提示词和预检都不会创建收费任务。

## 隐私与费用提示

- 确认生成后，参考图片会通过随机的 Cloudflare 临时 HTTPS 地址提供给视频服务；隧道在任务完成、失败或超时后关闭。
- 视频 API 是收费服务，价格和能力以服务商当前文档为准。
- 创建任务请求不会自动重试，避免网络响应不确定时产生重复扣费。
- 本项目与 Google、Cloudflare 或接口服务商不存在官方隶属关系。

## 验证

macOS：

```bash
python3 skills/generate-product-video-prompt/scripts/test_generate_video.py
python3 "$HOME/.codex/skills/.system/skill-creator/scripts/quick_validate.py" \
  skills/generate-product-video-prompt
```

Windows PowerShell：

```powershell
py -3 skills\generate-product-video-prompt\scripts\test_generate_video.py
```

自动化测试使用本地模拟接口，不会创建真实视频任务或产生费用。GitHub Actions 会在 macOS 和 Windows 上同时运行测试。

## License

[MIT](LICENSE)
