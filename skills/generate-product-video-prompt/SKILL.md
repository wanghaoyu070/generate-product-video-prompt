---
name: generate-product-video-prompt
description: 根据用户上传的一张或多张同一商品参考图片，使用商品分析师、创意路由器、导演、分镜师、制片检查和一致性审片的轻量 Agentic 工作流，生成商品档案、导演方案、4～5镜头结构化分镜和固定10秒中文音视频提示词；经用户明确确认后，通过腾讯 COS 随机临时公开对象的纯 HTTPS 地址或 Cloudflare 临时隧道上传图片，将已锁定的提示词与图片提交 google_omni 视频API，监控任务、检查成片音轨与响度并下载到桌面。用于 macOS 或 Windows 上的“根据商品图生成视频”“设计商品视频分镜”“修改某个镜头”“确认生成视频”“做10秒带声音的商品展示视频”“接入对象存储”“检查视频声音”“继续查询视频任务”等请求；收费生成前必须经过固定口令确认。
---

# 商品视频导演与成片生成器

## 目标

把商品图片转化为经过规划、审片和确定性编译的 10 秒商品视频方案，而不是直接写一段即兴提示词。默认生成一份商品档案、一个创意路线、一个导演方案和 4～5 个包含首帧—运动—尾帧的连续镜头；用户确认最新版方案后，只调用一次收费视频 API，将成片下载到桌面并执行音频质量检查。

内部角色由当前 Codex 依次完成，不调用额外外部 LLM、图像模型或视频模型。默认 Cloudflare 通道仍只需要一个视频 API Key；腾讯 COS 是解决临时隧道受限问题的可选上传通道。

## 收费操作安全规则

- 图片分析、商品档案、导演方案、分镜、审片、提示词编译、计划锁验证和预检均不得创建视频任务。
- 只有用户在最新版创意方案、分镜和最终提示词生成后明确回复精确口令 `确认生成视频`，才可调用收费创建任务接口。
- `可以了`、`开始吧`、`生成` 等近似表达不能替代固定口令。
- 每次编译输出唯一 `PLAN_ID`。提示词、图片内容、图片数量、图片顺序或结构化计划变化后，旧计划锁和旧确认立即失效。
- 用户要求修改导演方案、任一镜头、声音或参考图片后，必须重新审片、重新编译并重新获得固定口令。
- 创建任务请求失败或响应不确定时不得自动再次提交；应报告错误，避免重复扣费。
- 使用已有任务 ID 恢复查询不创建新任务，无需再次收费确认。

## 阶段一：Agentic 规划与确认

1. 检查本次请求包含 1～7 张可读取的同一商品图片。
   - 没有图片或图片无法读取时，简短要求用户重新上传，然后停止。
   - 图片明显包含多个不同商品且无法判断目标商品时，简短要求用户指定一个商品，然后停止。
   - 多张图片可合理视为同一商品的配色、角度、细节或使用状态时，将其作为联合视觉参考。
2. 完整读取 [references/agentic-workflow.md](references/agentic-workflow.md) 和 [references/video-prompt-spec.md](references/video-prompt-spec.md)。
3. 按顺序完成商品分析师、创意路由器、导演、分镜师、制片检查员和一致性审片员六个内部阶段：
   - 建立只包含图片可确认事实的 `product_bible`，为每张图片分配稳定的 `Image N` 职责；
   - 在 `wearable_showcase`、`functional_demo`、`detail_montage`、`hero_product` 中选择一种路线；
   - 生成单场景导演方案，明确目标、受众、钩子、节奏、视觉弧线、声音弧线和收尾；
   - 生成 4～5 个连续镜头，每镜头不少于 1.2 秒，总计严格覆盖 0.0～10.0 秒；
   - 每镜头写明目的、参考图、静态首帧、主体与镜头运动、静态尾帧、机位、转场、音乐、音效和约束；
   - 审片评分达到 85 分且没有阻断问题。未通过时内部修订，最多两轮。
   - 生成 `delivery_brief`：完整计划继续用于审片，API 执行版只保留商品锚点、场景、4～5 条紧凑镜头指令、声音和核心限制。
4. 将完整计划写入系统临时目录中的 UTF-8 JSON 文件。不得把 API Key 写入计划、提示词、日志或回复。
5. 运行确定性编译器，不得手工绕过或修改编译结果：

```bash
python3 "$HOME/.codex/skills/generate-product-video-prompt/scripts/plan_video.py" compile \
  --plan-file /tmp/product-video-plan.json \
  --images /absolute/image-1.jpg /absolute/image-2.jpg \
  --prompt-file /tmp/product-video-prompt.txt \
  --lock-file /tmp/product-video-plan.lock.json
```

Windows 使用 `py -3` 和 Windows 临时目录。编译失败时按错误修改结构化计划并重新审片，不得调用收费接口。
6. 检查编译器输出的 `PROMPT_CHARS`、`PROMPT_QA` 和 `PROMPT_BUDGET`。提示词硬上限为 2400 字符，建议 1200～2200；超限时压缩 `delivery_brief` 后重新编译，不得截断或手改结果。原样向用户展示：
   - `创意方案`：路线、核心目标、场景、视觉推进、声音方向、计划评分、`PLAN_ID` 和 `PROMPT_CHARS`；
   - `分镜摘要`：按时间列出 4～5 个镜头的目的、关键动作与主要参考图；
   - `最终提示词`：编译器生成的一整段提示词，不手工改写。
7. 最后另起一段固定输出：`若创意方案、分镜和提示词均已确认，请回复“确认生成视频”。该操作将调用收费接口。`
8. 用户要求局部修改时，尽量保留未受影响的商品档案和镜头；重新检查相邻镜头连续性、更新评分并重新编译。图片变化或创意路线变化时重新规划全部受影响下游内容。

## 阶段二：确认后生成视频

1. 收到精确口令 `确认生成视频` 后，确认当前对话中存在：
   - 最新一版已展示给用户的 `PLAN_ID`；
   - 对应的结构化计划、编译提示词和计划锁；
   - 与计划锁一致的 1～7 张本地商品图片。
2. 完整读取 [references/video-api.md](references/video-api.md)。
3. 判断系统并选择 Python 命令：macOS 优先 `python3`，Windows 优先 `py -3`，不可用时再寻找 `python`。
4. 先运行 `plan_video.py verify`，确认提示词、图片内容和图片顺序仍与最新版计划锁一致。失败时停止并重新规划或编译，不得创建任务。
5. 运行 `generate_video.py preflight`。预检会检查图片、密钥、桌面路径和图片上传后端：四项 `TENCENT_COS_*` 环境变量齐全时优先使用腾讯 COS，否则使用 Cloudflare；COS 变量只配置一部分时必须停止并指出缺项，不得静默回退。失败时停止，不得创建任务。缺少视频密钥时要求用户在自己的终端运行 `configure-key`，不得让用户在对话中粘贴任何密钥。
6. 预检通过后运行 `execute`，原样传入计划锁、编译提示词、对应图片和固定确认口令：

```bash
python3 "$HOME/.codex/skills/generate-product-video-prompt/scripts/generate_video.py" execute \
  --prompt-file /tmp/product-video-prompt.txt \
  --plan-lock /tmp/product-video-plan.lock.json \
  --images /absolute/image-1.jpg /absolute/image-2.jpg \
  --confirmation 确认生成视频
```

```powershell
py -3 "$HOME\.codex\skills\generate-product-video-prompt\scripts\generate_video.py" execute `
  --prompt-file "$env:TEMP\product-video-prompt.txt" `
  --plan-lock "$env:TEMP\product-video-plan.lock.json" `
  --images "C:\absolute\image-1.jpg" "C:\absolute\image-2.jpg" `
  --confirmation 确认生成视频
```

7. 运行期间关注 `PROMPT_CHARS=`、`PLAN_ID=`、`IMAGE_UPLOAD_BACKEND=`、`IMAGE_ACCESS=`、`IMAGE_UPLOAD=`、`IMAGE_CLEANUP=`、`TASK_ID=`、`STATUS=`、`FAILURE_STAGE=`、`PROVIDER_CREATED_AT=`、`PROVIDER_UPDATED_AT=`、`AUDIO_TRACK=`、`AUDIO_QA=`、`AUDIO_WARNING=` 与 `OUTPUT_PATH=`。异步等待时至少每 60 秒提供一次简短进度更新。
8. 成功后报告桌面成片路径。`AUDIO_QA=warning` 时报告具体音轨异常；`AUDIO_QA=skipped` 时说明只完成基础检查。音频异常不得删除成片、修改原音轨或自动重新生成。
9. 失败或超时时报告任务 ID、错误、失败阶段和供应商时间字段，不得重新提交。成功、失败或中断后删除 COS 临时对象或关闭图片隧道，并清理临时计划、提示词、计划锁和暂存图片。`IMAGE_CLEANUP=warning` 时提醒用户检查 COS 中的临时前缀，不得因此删除成片或重新提交。

## 恢复已有任务

用户要求继续查询已有任务，或此前返回了 `TASK_ID` 但未完成时，运行：

```bash
python3 "$HOME/.codex/skills/generate-product-video-prompt/scripts/generate_video.py" resume \
  --task-id <TASK_ID>
```

Windows 使用同一 `resume` 子命令并通过 `py -3` 运行。恢复查询不得创建新任务。成功时下载并验证视频；处理中则继续轮询至完成或超时。

## 首次密钥配置

用户唯一需要手动配置的是 API Key。`configure-key` 在 macOS 写入当前用户钥匙串，在 Windows 使用当前用户 DPAPI 加密后写入 `%APPDATA%\generate-product-video-prompt\api-key.dpapi`。环境变量 `WUYINKEJI_API_KEY` 始终具有最高优先级。密钥只在用户本机终端配置，不得保存到 Skill、Git、计划文件或对话内容。

## 可选腾讯 COS 图片上传

Cloudflare 临时隧道受网络或代理限制时，完整读取 [references/tencent-cos.md](references/tencent-cos.md)。只有四项 COS 环境变量全部存在时启用 COS，并在预检中输出 `IMAGE_UPLOAD_BACKEND=tencent-cos`。COS 必须保持 Bucket 默认私有，只将随机临时前缀下的本次对象设为 `public-read`，向视频接口提供不带签名查询参数的纯 HTTPS URL，并在任务结束后删除；不得输出 Bucket、SecretId、SecretKey、对象签名或完整对象 URL。如果 Bucket 阻止公共访问或密钥无权设置对象 ACL，必须在收费提交前停止。未配置任何 COS 变量时继续使用 Cloudflare，保持原有安装体验。

## 用户要求覆盖规则

将用户提供的平台、受众、场景、视觉风格、音频风格和重点卖点写入导演方案。用户明确要求静音、旁白或其他音乐风格时，覆盖默认“背景音乐＋自然音效”，但保持声音时间线连续。用户未补充信息时依据图片保守规划，不追问非必要信息，不虚构参数、材质、功能或品牌故事。

## 输出纪律

规划完成时只展示创意方案、分镜摘要、编译后的最终提示词和固定收费确认提示，不展示内部 JSON 或角色推理过程。最终提示词必须以“请严格基于本次上传的商品参考图片进行视频生成。”开头。生成完成后只报告结果、桌面路径和必要的音频 QA 告警；失败时说明错误和可恢复的任务 ID。
