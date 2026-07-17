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
3. 上传时通过对象级 `x-cos-acl: public-read` 仅公开本次随机临时对象；不修改 Bucket ACL。
4. 向视频接口提供不带签名查询参数的纯 HTTPS URL，逐张验证匿名公网可读后才允许调用收费接口。
5. 任务结束后删除全部临时对象。删除失败时输出 `IMAGE_CLEANUP=warning`，但不删除成片、不重复生成。

Bucket 可保持私有。如果开启了“阻止公共访问”或 CAM 密钥没有设置对象 ACL 的权限，匿名验证会在收费提交前失败。此时只允许随机临时前缀下的对象级 `public-read`，不得将整个 Bucket 设为公开写入或公开读写。建议为临时前缀配置 1 天生命周期规则作为清理兜底。

所用 SecretKey、Bucket、对象签名和完整对象 URL 不得出现在日志或回复中。
