# Evidence-Grounded Visual AI Paper Assistant

面向 CV、深度估计和视觉 AI 论文的可验证检索与问答系统。它不是通用“上传 PDF 聊天”：回答必须附带论文原文和 PDF 物理页码，证据不足时拒绝作答。

原有的 MinerU PDF 转 Markdown 与页码映射命令仍然保留；系统服务在这一解析层之上增加文档分块、混合检索、重排、引用问答、反馈和评测。

## 数据流

```text
PDF 批量上传
  -> MinerU OCR 与版面解析
  -> Markdown + PDF 页码映射（自动验收）
  -> 按章节、段落和页码分块
  -> PostgreSQL 元数据 + Qdrant 向量增量索引
  -> BM25 / 向量 / RRF 混合检索
  -> Cross-Encoder 重排
  -> 答案 + PDF 页码 + 原文引用 + 置信度 / 拒答
```

Redis 保存异步解析队列和检索缓存。API 与 Worker 输出结构化 JSON 日志，包括检索方式、延迟、引用数量和错误。

服务启动时会自动创建缺失的数据表，并为已有的 `documents` 表补上证据验收字段；现有 Compose 数据卷可以直接升级。

## 哪些能力复用，哪些能力自己实现

项目把成熟组件放在基础设施层，把论文证据链放在应用层：

| 层 | 采用的基础 | 项目自己的工作 |
| --- | --- | --- |
| 解析 | MinerU OCR 与版面解析 | 内容块到 Markdown、PDF 页码的映射验收 |
| 存储 | PostgreSQL、Qdrant、Redis | 文档状态、分块元数据、索引版本和回答审计 |
| 检索 | rank-bm25、Sentence Transformers、BGE Reranker | BM25/向量 RRF 融合、检索轨迹和阈值拒答 |
| 生成 | OpenAI-compatible LLM | 只能使用检索证据、引用编号校验、页码校验 |
| 评测 | BEIR/Ragas 的指标思想 | 面向视觉 AI 论文的页码标注集与引用正确率 |
| 界面 | Streamlit | 论文状态、证据展开、PDF 页码和 Markdown 行定位 |

PaperQA 可参考科学论文证据组织，Kotaemon 可参考引用交互，Haystack 可参考 Pipeline 拆分；它们不是本系统的运行依赖。这样项目的核心仍然是可复核的证据链，而不是把通用聊天框套在 PDF 上。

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

回答生成后会检查：引用编号是否存在、证据是否有原文、内容哈希和记录的 Markdown 行是否一致、PDF 页码是否有效、是否超出文档总页数、跨页证据是否被标记。校验失败的回答会自动拒答，并把检索轨迹、置信度和校验结果写入 `answer_audits` 表。`/v1/answer` 返回的 `audit_id` 可用于后续反馈和错误分析。

这个自动校验确认引用来源和页码的结构完整性，尚不能判断答案中的每项事实是否真的被原文支持。事实支持度需要人工标注的问题集和后续评测；目前的 `confidence` 是检索相关性启发式分数，不能解释为校准后的正确概率。

## Docker Compose 启动

需要 Docker Desktop。第一次构建会安装 MinerU、PyTorch 和模型相关依赖，镜像较大；第一次检索还会下载 embedding 和 reranker 模型。
Compose 默认只把 API 和界面绑定到本机 `127.0.0.1`，供单人本地使用。

```powershell
cd C:\Users\hongy\Desktop\MinerU\mineru-book-tool
Copy-Item .env.example .env
docker compose up --build -d
docker compose ps
```

启动后：

- Web 界面：<http://localhost:8501>
- API 文档：<http://localhost:8000/docs>
- 健康检查：<http://localhost:8000/health>

查看解析进度和错误：

```powershell
docker compose logs -f worker
docker compose logs -f api
```

停止服务但保留论文和索引：

```powershell
docker compose down
```

只有明确要删除数据库、论文和索引时才运行 `docker compose down -v`。

## 问答模型

未配置 LLM 时，系统仍可完成 OCR、混合检索、重排、拒答和页码引用，并返回最相关原文。要生成归纳答案，可在 `.env` 中配置任意 OpenAI-compatible 接口：

```dotenv
EVIDENCE_LLM_BASE_URL=http://host.docker.internal:11434/v1
EVIDENCE_LLM_API_KEY=
EVIDENCE_LLM_MODEL=qwen2.5:7b
```

生成器只能引用检索结果中的 `[S1]`、`[S2]` 等证据；服务会丢弃不存在的引用。页码来自 MinerU 内容块与 Markdown 的映射，不由 LLM 猜测。

## API

| 方法 | 路径 | 作用 |
| --- | --- | --- |
| `POST` | `/v1/documents` | 批量上传 PDF；相同 SHA-256 不重复入库 |
| `GET` | `/v1/documents` | 查看论文和解析状态 |
| `GET` | `/v1/jobs/{job_id}` | 查看异步任务阶段和进度 |
| `POST` | `/v1/search` | BM25、向量或混合检索，可选重排 |
| `POST` | `/v1/answer` | 带引用、置信度和拒答结果的问答 |
| `POST` | `/v1/feedback` | 保存有用/无用反馈和检索轨迹 |
| `GET` | `/v1/audits/{audit_id}` | 查看一次回答的证据校验和检索审计 |

示例：

```powershell
$body = @{
  query = "What does the scale-invariant loss improve?"
  mode = "hybrid"
  rerank = $true
  limit = 8
  document_ids = @()
} | ConvertTo-Json

Invoke-RestMethod http://localhost:8000/v1/answer `
  -Method Post -ContentType "application/json" -Body $body
```

返回的每条引用包含 `document_id`、PDF 起止页、`markdown_line_from`、`markdown_line_to`、分块类型和原文片段。`retrieval_trace` 会记录 BM25 候选数、向量候选数、融合候选数、是否命中缓存、重排状态和最高分。

## 系统评测

评测集使用 JSONL，每题必须人工标注：类别、是否可回答、论文标题和正确 PDF 页码。模板见 `eval/questions.example.jsonl`。正式结果不能使用模板占位符；应从实际收录论文构建 100–200 题，覆盖方法、数据集、实验、消融、跨段落和无答案问题。

```powershell
.\.venv\Scripts\python.exe -m evidence_ai.evaluation `
  .\eval\questions.jsonl -o .\eval\results.json
```

命令会对比四种配置并输出 `Recall@5`、`MRR`、引用正确率、拒答准确率和 P95 延迟：仅向量、仅 BM25、混合检索、混合检索加重排。

## 独立 PDF 转换工具

不启动整套服务时，仍可只使用原来的本地转换器：

```powershell
Set-ExecutionPolicy -Scope Process Bypass
.\setup.ps1
.\run.ps1 -Pdf "D:\papers\paper.pdf" -OutputDir "D:\papers\paper-output"
```

搜索、验收和从 MinerU 原始结果重建：

```powershell
.\.venv\Scripts\python.exe .\mineru_book.py search .\paper-output "关键词"
.\.venv\Scripts\python.exe .\mineru_book.py verify .\paper-output
.\.venv\Scripts\python.exe .\mineru_book.py rebuild .\paper.pdf -o .\paper-output
```

最终输出包含 Markdown、页码映射 JSON/Markdown、图片、MinerU 原始结果和日志。`verify` 要求页码匹配率为 100%、Markdown 图片丢失数为 0。

## 本地测试

旧的 `.venv` 只含 MinerU 依赖时，先安装服务依赖：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-api.txt
$env:PYTHONPATH=(Get-Location).Path
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

GitHub Actions 会在每次 push 和 pull request 时运行单元测试。
