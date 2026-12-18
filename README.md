# MangaLens (Cloud Run + iPhone 快捷指令漫画翻译器)

在 **X (Twitter) 官方 App** 中刷日文/韩文同人漫画时，**轻点 iPhone 背面两下** → 自动截图 → 返回 **「上半屏高清漫画原图 ＋ 中间可拖动分隔条 ＋ 下半屏可滚动中文译文（带原文前两字对照）」**，看完关闭继续刷 X。

---

## 核心特性：画作原图绝对不发给任何 AI

为了尊重同人圈画师的「AI 学習禁止 / No AI」意愿，本项目采用 **「容器内离线 OCR ＋ 纯文字翻译」** 架构：

```text
iPhone 截图 ──▶ 你自己的 Google Cloud Run 容器（纯内存处理，不写硬盘、不存图）
                  ├─ 1. 开源传统 OCR（RapidOCR）离线抠出气泡日文与位置坐标
                  ├─ 2. 按日漫「先上下分镜、同排从右往左」排好阅读顺序
                  ├─ 3. 只把纯文字台词发给 Gemini 翻译（绝不发送任何图片字节！）
                  └─ 4. 原图裁掉黑边拼成上半屏分屏网页返回手机，随后立刻从内存销毁
```

### 源码透明自查位置
- **`app/translator.py`**：顶部甚至**没有导入任何图片库**（无 PIL / OpenCV / base64），调用 Gemini API 时只传纯文本 `contents=prompt`。
- **`app/ocr.py` & `Dockerfile`**：构建镜像时将开源传统 OCR 模型（`RapidOCR`）打入容器本地，运行时 100% 离线认字。
- **`/health` 接口**：部署后访问 `/health` 会明确返回 `"ocr": "local-rapidocr", "translator": "gemini-text-only"`。

---

## 费用与使用门槛

- **不需要购买 Google AI Pro**，普通免费 Google 账号即可使用。
- **日常花费接近 ¥0**：
  - Google Cloud Run 每月自带永久免费额度（200 万次请求、180,000 vCPU 秒、360,000 GiB 秒、1 GB 流量），不看漫画时自动缩容到 0 实例，无待机费；
  - 搭配 Google AI Studio 的 Free Tier Gemini API Key 即可免费调用纯文本翻译。
- **唯一前提**：Google Cloud 要求部署 Cloud Run 的项目绑定一个结算账号（需支持外币的 Visa / Mastercard 卡验证，即使实际消费为 \$0）；若免费 Key 遇高峰限流，可使用免费未绑结算的独立项目生成 Free Tier Key。

---

## 部署步骤（无需在电脑安装任何工具，3 分钟搞定）

### 第一步：获取免费 Gemini API Key
1. 打开 [Google AI Studio API Keys](https://aistudio.google.com/apikey)。
2. 点击 **Create API key**（建议建在一个**未绑定结算**的新项目里，享受 Free Tier 免费额度），复制 `AIza...` 开头的 Key。

### 第二步：在 Google Cloud Shell 一键部署
1. 打开 [Google Cloud Console](https://console.cloud.google.com/)，选择一个已关联结算账号的项目。
2. 点击右上角 **`>_`** 图标打开 **Cloud Shell**。
3. 在终端执行（把仓库地址换成你的 GitHub 仓库地址，或直接上传本目录压缩包）：

```bash
git clone https://github.com/yangweiing/mangalens-cloudrun.git mangalens-cloudrun
cd mangalens-cloudrun
bash deploy.sh
```

4. 按提示粘贴 `GEMINI_API_KEY` 回车、`ACCESS_TOKEN` 回车，等待 3–4 分钟后会打印出你的专属 **接口地址 (URL)** 和 **`X-Access-Token`**。

### 第三步：配置 iPhone 快捷指令（仅 3 步）
打开 iPhone **「快捷指令」App** → 右上角 **`+`** 新建，命名为 **`漫画翻译`**，添加以下 3 个操作：

1. **截屏**（Take Screenshot）
2. **转换图像**（推荐提速：把 `截屏` 转为 `JPEG`，展开质量拉到 75%，上传体积缩小 15 倍、快 2 秒）
3. **获取 URL 内容**（Get Contents of URL）
   - **URL**：填入 `https://你的服务域名/translate`（自动识别日语/韩语并匹配对应阅读顺序，无需手动切换）
   - 点开 **`>`** 展开：
     - **方法**：`POST`
     - **请求头**：键填 `X-Access-Token`，文本填你设置的密钥
     - **请求体**：选 **`文件`** → 变量选上一步的 **`转换后的图像`**（或 **`截屏`**）
4. **快速查看**（Quick Look，自动连接 `URL 的内容`）

最后在 iPhone **设置 → 辅助功能 → 触控 → 轻点背面 → 轻点两下** 中绑定 **`漫画翻译`** 即可！

---

## 自定义角色词库
编辑 `glossary.json` 可自由增删你追的番/CP 专属角色译名，改完后在 Cloud Run 控制台 `Source → Edit source` 保存或重跑 `bash deploy.sh` 即生效。
