# Visual Paper Evidence

用 MinerU 解析计算机视觉论文，保留 PDF 物理页码，再做检索和问答。回答附带原文与页码；检索证据不足时返回拒答。

## 系统流程

```text
PDF
  → MinerU OCR 与版面解析
  → Markdown 与 PDF 页码映射
  → 章节/段落分块
  → PostgreSQL 元数据与 Qdrant 向量索引
  → BM25 + 向量 + RRF 混合检索
  → Cross-Encoder 重排
  → 带原文、页码和检索分数的回答
```

Redis 保存解析任务队列和检索缓存。API 记录检索方式、延迟与引用数量。

服务启动时会自动创建缺失的数据表，并为已有的 `documents` 表补上证据验收字段；现有 Compose 数据卷可以直接升级。

## 实现边界

| 层 | 采用的基础 | 项目自己的工作 |
| --- | --- | --- |
| 解析 | MinerU OCR 与版面解析 | 内容块到 Markdown、PDF 页码的映射验收 |
| 存储 | PostgreSQL、Qdrant、Redis | 文档状态、分块元数据、索引版本和回答审计 |
| 检索 | rank-bm25、Sentence Transformers、BGE Reranker | BM25/向量 RRF 融合、检索轨迹和阈值拒答 |
| 生成 | OpenAI-compatible LLM | 只能使用检索证据、引用编号校验、页码校验 |
| 评测 | 常用检索指标 | 按论文和页码计算召回、排序、引用与拒答指标 |
| 界面 | Streamlit | 论文状态、证据展开、PDF 页码和 Markdown 行定位 |

PaperQA、Kotaemon 和 Haystack 是设计参考，不是运行依赖。

## 证据链数据

每个分块至少保存以下字段：

```json
{
  "section": "Experiments",
  "block_type": "table",
  "page_from": 7,
  "page_to": 8,
  "markdown_line_from": 142,
  "markdown_line_to": 158,
  "content_hash": "..."
}
```

回答生成后检查引用编号、页码范围、内容哈希和记录的 Markdown 行。校验失败时拒答，并将检索分数和校验结果写入 `answer_audits`；`/v1/answer` 返回记录的 `audit_id`。

校验能确认引用指向已索引的原文，不能证明答案的每个事实都受原文支持。接口中的 `confidence` 是检索相关性分数，不是答案正确的概率。

## 启动

需要运行中的 Docker Desktop。首次构建会下载 MinerU、PyTorch 和检索模型。Compose 将 API 和界面绑定到本机 `127.0.0.1`。

复制环境变量模板并启动服务：

```powershell
Copy-Item .env.example .env
docker compose up --build -d
docker compose ps
```

服务地址：

- Web：<http://localhost:8501>
- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

停止服务可运行 `docker compose down`。

## 问答模型

未配置 LLM 时返回相关原文。需要归纳式回答时，配置 OpenAI-compatible 接口：

```dotenv
EVIDENCE_LLM_BASE_URL=http://host.docker.internal:11434/v1
EVIDENCE_LLM_API_KEY=
EVIDENCE_LLM_MODEL=qwen2.5:7b
```

无效引用会使该次回答拒答。页码由解析阶段生成的映射提供。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/v1/documents` | 批量上传 PDF，并按 SHA-256 去重 |
| `GET` | `/v1/documents` | 查询文档及解析状态 |
| `GET` | `/v1/jobs/{job_id}` | 查询异步任务进度 |
| `POST` | `/v1/search` | 执行 BM25、向量或混合检索 |
| `POST` | `/v1/answer` | 返回带引用、置信度和拒答状态的回答 |
| `POST` | `/v1/feedback` | 保存反馈和检索轨迹 |
| `GET` | `/v1/audits/{audit_id}` | 查询回答的检索与引用校验记录 |

引用包含 PDF 起止页、Markdown 行范围、分块类型和原文片段。`retrieval_trace` 记录候选数、缓存命中和各阶段分数。

## 评测

评测集采用 JSONL 格式，字段包括问题类别、可回答性、目标文档与正确页码。示例见 `eval/questions.example.jsonl`。

```powershell
python -m evidence_ai.evaluation eval/questions.jsonl -o eval/results.json
```

评测脚本比较向量检索、BM25、混合检索和混合检索加重排，输出 `Recall@5`、`MRR`、引用正确率、拒答准确率与 P95 延迟。示例文件仅用于展示格式，正式结果需要人工标注的数据集。

## 独立 PDF 转换

解析与页码映射工具也可单独运行：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup.ps1
.\run.ps1 -Pdf "D:\papers\paper.pdf" -OutputDir "D:\papers\paper-output"
```

```powershell
python .\mineru_book.py search .\paper-output "关键词"
python .\mineru_book.py verify .\paper-output
python .\mineru_book.py rebuild .\paper.pdf -o .\paper-output
```

`verify` 检查页码映射和 Markdown 图片引用是否完整。

## 测试

```powershell
python -m pip install -r requirements-api.txt
$env:PYTHONPATH=(Get-Location).Path
python -m unittest discover -s tests -v
```

GitHub Actions 在 push 和 pull request 时执行静态检查与单元测试。

## 已知限制

- OCR 与版面解析质量受扫描清晰度和论文布局影响。
- PDF 物理页码不同于论文印刷页码，接口返回的是前者。
- Docker 镜像及本地模型需要较多磁盘空间和内存。
- 引用约束可以降低无依据回答，但不能替代人工核查原文。
