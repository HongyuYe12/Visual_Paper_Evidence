# Evidence-Grounded Visual AI Paper Assistant

面向计算机视觉论文的可验证检索与问答系统。系统使用 MinerU 解析 PDF，在保留物理页码映射的基础上完成分块、混合检索、重排与引用生成；证据不足时返回拒答结果。

## 系统流程

```text
PDF
  → MinerU OCR 与版面解析
  → Markdown 与 PDF 页码映射
  → 章节/段落分块
  → PostgreSQL 元数据与 Qdrant 向量索引
  → BM25 + 向量 + RRF 混合检索
  → Cross-Encoder 重排
  → 带原文、页码和置信度的回答
```

Redis 用于异步任务和检索缓存。API 与 Worker 输出结构化日志，记录检索方式、延迟、引用数量和错误信息。

## 启动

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

首次构建需要下载 MinerU、PyTorch 及检索模型。停止服务可运行 `docker compose down`。

## 问答模型

未配置 LLM 时，系统仍可完成解析、检索、重排、拒答和页码引用，并返回相关原文。归纳式回答支持 OpenAI-compatible 接口：

```dotenv
EVIDENCE_LLM_BASE_URL=http://host.docker.internal:11434/v1
EVIDENCE_LLM_API_KEY=
EVIDENCE_LLM_MODEL=qwen2.5:7b
```

生成器只能引用检索结果中的证据编号；无效引用会被过滤。页码来自解析阶段生成的映射，而非语言模型推断。

## API

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| `POST` | `/v1/documents` | 批量上传 PDF，并按 SHA-256 去重 |
| `GET` | `/v1/documents` | 查询文档及解析状态 |
| `GET` | `/v1/jobs/{job_id}` | 查询异步任务进度 |
| `POST` | `/v1/search` | 执行 BM25、向量或混合检索 |
| `POST` | `/v1/answer` | 返回带引用、置信度和拒答状态的回答 |
| `POST` | `/v1/feedback` | 保存反馈和检索轨迹 |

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
