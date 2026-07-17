# 腾讯 COS 临时图片上传

腾讯 COS 是可选上传通道。未配置时 Skill 自动使用 Cloudflare，原有用户仍只需配置视频 API Key。

## 配置

COS 通道使用 Python 标准库生成腾讯云 XML API HMAC-SHA1 签名，并由系统 `curl` 完成上传和删除，不需要安装额外 Python SDK。

在运行 Codex 的同一用户环境中设置以下变量：

- `TENCENT_COS_REGION`：存储桶地域，例如 `ap-guangzhou`。
- `TENCENT_COS_SECRET_ID`：腾讯云 API SecretId。
- `TENCENT_COS_SECRET_KEY`：腾讯云 API SecretKey。
- `TENCENT_COS_BUCKET`：完整存储桶名称，通常包含 AppId，例如 `example-1250000000`。

macOS / Linux 当前终端示例：

```bash
export TENCENT_COS_REGION="ap-guangzhou"
export TENCENT_COS_SECRET_ID="你的SecretId"
export TENCENT_COS_SECRET_KEY="你的SecretKey"
export TENCENT_COS_BUCKET="你的Bucket-AppId"
```

Windows PowerShell 当前终端示例：

```powershell
$env:TENCENT_COS_REGION="ap-guangzhou"
$env:TENCENT_COS_SECRET_ID="你的SecretId"
$env:TENCENT_COS_SECRET_KEY="你的SecretKey"
$env:TENCENT_COS_BUCKET="你的Bucket-AppId"
```

不要把真实凭据写入 Skill、Git、计划文件、提示词或对话。建议使用只允许目标 Bucket 上传、读取和删除临时对象的最小权限子账号密钥。

## 执行行为

1. `preflight` 检查四项变量；只配置一部分时直接失败。
2. 为每次执行创建随机对象前缀，不上传原始文件名。
3. 逐张上传并生成 7200 秒 HTTPS 预签名 GET URL。
4. 验证 URL 公网可读后，才允许调用收费视频接口。
5. 任务结束后删除全部临时对象。删除失败时输出 `IMAGE_CLEANUP=warning`，但不删除成片、不重复生成。

所用 SecretKey、Bucket、对象签名和完整预签名 URL 不得出现在日志或回复中。
