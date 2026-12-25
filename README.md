# 译书 · EPUB/PDF/azw3 翻译工作台

本地运行的电子书翻译软件：**读取结构 → 拆解文字块与美术素材 → 翻译 → 嵌入字组合成翻译本**。
原件永不改动，拆解后的素材完整保留在工作目录中。

支持格式：**epub / PDF（文本型+画集扫描件）/ azw3（含新版 ZAKH 容器）**。
图片型内容由本地视觉模型 **qwen3-vl:8b（Ollama）** 识别文字后进入翻译管线。

## 快速开始

1. 双击 `start.bat`（首次自动装依赖，浏览器自动打开 `http://127.0.0.1:8765`）
2. 「＋ 导入电子书」→ 书库选择或上传 epub/pdf/azw3 → 自动检测语言方向
3. 含图片的项目点「识别图片」（本地 qwen3-vl 逐张识别，可后台/暂停/续跑）
4. 「开始翻译」→ 实时进度 → 「合成 EPUB」→ 「下载翻译本」

## 翻译引擎

- **DeepSeek API**（默认读 `<HOME>\.dsh\.credentials.yaml` 的 key，设置中可覆盖；支持任意 OpenAI 兼容接口）
- **本地图像识别**：Ollama qwen3-vl（设置中可改地址/模型），OCR 结果作为文字块自动进入 DeepSeek 翻译（术语表同样生效）
- 批量段落请求 + 批间上下文；术语表（人名/地名统一）可手动管理 + CSV 导入导出

## 各格式处理方式

| 格式 | 文字提取 | 图片 | 翻译本 |
|---|---|---|---|
| epub | XHTML 段落/标题/列表 | 插图提取为 img 块（qwen3-vl 识别） | 原 epub 无损合成（未译文件逐字节复制） |
| PDF 文本型 | PyMuPDF 行→段合并（页眉/页码过滤） | 嵌入图提取 | 重建 epub（原文/译文段落 + 图下译文） |
| PDF 画集/扫描 | 无文本层 → 整页渲染 + qwen3-vl 识别 | 嵌入图或页面渲染图 | 重建 epub（原图 + 图下译文，漫画字幕式） |
| azw3 | KindleUnpack 解包（含 ZAKH 容器剥离）→ 复用 epub 管线 | 同上 | 原 epub 无损合成 |

## 数据保留

```
projects/<项目id>/
├─ book.epub / book.pdf / book.azw3   原件副本（源文件永不改动）
├─ source/    完整拆解素材树（图片/CSS/字体/页缩略图，全部保留）
├─ cover.jpg  封面
├─ state.db   全部状态（结构/文字块/OCR 原文/译文/术语表）
└─ output/    合成的翻译本
```

- 文字块：段落/标题/列表/表格单元格；含图混合段落按文本节点拆分
- 图片块：整图识别 → OCR 原文 → 译文嵌入图片下方（原图完整保留）
- 断点续翻/续识：进度全在 SQLite，随时重启继续；每段可手动编辑/确认/重翻/重新识别

## 功能清单

- 三格式导入（书库扫描 / 文件上传）；语言自动检测（可改）
- 章节/页树 + 进度；段落原/译对照编辑（Ctrl+Enter 保存、乐观锁）
- 图片卡片（缩略图 + OCR 原文 + 译文 + 重新识别）；筛选（待识别/已识别/待译/已译/已确认/失败）
- 整章预览；术语表（CRUD + CSV）；翻译/识别 暂停/继续、熔断保护、费用估算
- **目录导航栏**（独立于翻译）：读取原文件目录导航（epub/azw3 的 NCX/nav、PDF 书签 outline），层级树显示，点击定位到标题块所在页并高亮
- **AI 生成目录**：原文件无目录时，用本地 Ollama 抓取标题生成导航目录（nav 表，只读不改 blocks、不参与翻译/合成）
- 设置：DeepSeek key/模型/并发/批量/温度、Ollama 地址/模型/DPI、端口

## 测试

```
python -m unittest discover -s tests -v
```

## 目录结构

```
app/
├─ importers/    epub_importer（epub/azw3 共用）· pdf_importer（PyMuPDF）· azw3_importer（KindleUnpack）
├─ epub/         parse 解析 · extract 块提取/回嵌（含 img 图下译文）· build 无损合成
├─ builders/     epub_from_dir（PDF 重建输出）
├─ vision/       client（Ollama qwen3-vl）· runner（OCR 任务循环）
├─ translate/    client（DeepSeek）· prompts · runner（翻译任务循环）
├─ routers/      REST API
└─ vendor/       KindleUnpack（固定 commit bf0ca6e，GPL v3）
web/             前端（原生 JS，无构建）
projects/        项目数据（运行时生成）
tests/           单元测试
```
