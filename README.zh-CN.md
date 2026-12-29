<p align="center">
  <img src="assets/genomi-logo.png" alt="Genomi logo" width="160">
  <br>
  <strong>你的 DNA，你的科学发现。</strong>
  <br>
  <a href="https://www.genomiagent.com/">官网</a>
  ·
  <a href="INSTALL_FOR_AGENTS.md">安装指南</a>
  ·
  <a href="docs/sources-and-libraries.md">数据源与手动配置</a>
  ·
  <a href="README.md">English</a>
</p>

<p align="center">
  <a href="https://www.python.org/downloads/"><img alt="Python" src="https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white&labelColor=111827"></a>
  <a href="https://github.com/exon-research/genomi/releases/tag/v0.1.0"><img alt="Version" src="https://img.shields.io/badge/version-0.1.0-2563EB?style=flat-square&labelColor=111827"></a>
  <a href="https://modelcontextprotocol.io/"><img alt="MCP" src="https://img.shields.io/badge/MCP-agent--native-7C3AED?style=flat-square&labelColor=111827"></a>
  <a href="SKILL.md"><img alt="Skill" src="https://img.shields.io/badge/skill-agent--ready-0E7490?style=flat-square&labelColor=111827"></a>
  <a href="#隐私与证据体系"><img alt="Local-first" src="https://img.shields.io/badge/privacy-local--first-15803D?style=flat-square&labelColor=111827"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-Apache--2.0-64748B?style=flat-square&labelColor=111827"></a>
</p>

# 基诺米 Genomi

**生命科学的下一次突破，可能改写我们对你 DNA 的认知；AI 的下一次突破，可能改写你从 DNA 中发现新线索的能力。Genomi 让你同时受益于两者。**

**基诺米（Genomi）** 是一套开源的**个人基因组学 Agent Harness**。它为你的 AI Agent——Codex、Claude Code、Gemini CLI、OpenCode、OpenClaw、Hermes 或任何 MCP 宿主——提供可检索的本地 DNA 索引、离线科学证据库、版本化模型预测层，以及随你一起成长的研究记忆。

今天问一个问题，半年后新论文或新模型发布时回来复盘，明年把同一份研究无缝交给更强的 AI 接着查。

*你的 DNA 不会变，你能从中发现的东西一直在增长。科学向前，你也可以一起向前。*

[观看演示](#实机演示) · [快速开始](#快速开始) · [AlphaGenome 个人预测](#哪些科学发现真正与你有关) · [拿公开基因组试水](#还没自己的-dna-文件拿公开数据先试)

---

## 实机演示

<p align="center">
  <a href="https://youtu.be/8CkoDNlyvZ0">
    <img src="https://img.youtube.com/vi/8CkoDNlyvZ0/maxresdefault.jpg" alt="Genomi 发布视频" width="640">
  </a>
</p>

- [把原始 DNA 文件解析成本地可检索数据库](https://youtu.be/mJUw6Lf8zEk)
- [让原始 DNA 文件留在你自己的主机上](https://youtu.be/Paj2ixdeZGk)
- [知道什么时候该说「不」和「我不知道」](https://youtu.be/-yXZhFDiYP0)
- [随着最新研究持续更新并重估结果](https://youtu.be/ih_7elp2H2w)

---

## 为什么需要专门的 Agent Harness？

前沿通用模型与持久推理 Agent 擅长综合推理、提出假设与长周期探索。Genomi 为它们提供底层确定性基础设施：

| 能力支柱 | Genomi 在代码层直接保证什么 |
| --- | --- |
| **硬隐私与完整性边界** | 不可变 SHA-256 校验快照、按会话显式授权门，以及全基因组 100% 离线匹配。 |
| **确定性个人基因组内核（AGI）** | 每次查询严格处理可调用性、参考区间、多等位基因拆分、`FILTER` + `FORMAT/FT` 与保留读段证据。 |
| **结构化科学证据** | 个人观测、计算预测、临床断言与 Agent 记忆清晰分离，显式保留模型依赖关系。 |
| **跨时间与跨模型连续性** | 版本化个人预测层、`evidence_updates` 跨版本对比、追加式 Journal 与 `.agi.age` 加密迁移。 |

> **Local-first. Agent-native. Evidence-grounded.**
> DNA 只测一次，但每一代更强的模型和每一项新研究，都应该让它变得更有价值。

---

## 快速开始

| 在你的电脑上 | 在你的 Muse 上 |
| --- | --- |
| 兼容 Claude Code、Codex、OpenCode、Gemini CLI、Cursor 等 MCP 宿主 | 在手机上直接与 Meta 个人 AI Agent 对话 |
| 在本机建立 Active Genome Index | 运行在你私有的 Muse 云端主机上 |
| 适合大体积 WGS/FASTQ 导入与离线批量匹配 | 随时随地接着既有研究继续查 |
| 给 Agent 贴一句安装指令即可 | 让 Muse 从 `poppy.json` 一句话安装 |

**在电脑上** — 把下面这段直接发给你的 Agent：

```text
Install and configure Genomi by following the instructions here:
https://raw.githubusercontent.com/exon-research/genomi/master/INSTALL_FOR_AGENTS.md
```

**在 Muse 上** — 让 Muse 从 `https://www.genomiagent.com/.well-known/poppy.json` 安装（[Muse 安装说明](INSTALL_FOR_AGENTS.md#muse-setup) · [Tailscale 自动迁移](docs/muse.md#automatic-migration-over-tailscale)）。

> **在电脑上起步，在手机上继续。**
> 使用端到端 `age` 加密，在设备之间迁移基因组索引（`.agi.age`）、研究日志（`.journal.age`）以及个人预测与快照证据包（`.evidence.age`）。

如需手动安装、CLI 更新（`genomi install --libraries everything`）或 MCP JSON 配置，见 [数据源与手动配置](docs/sources-and-libraries.md#manual-installation--mcp-configuration)。URL 抓取入口见 [`llms.txt`](llms.txt) 与 [`llms-full.txt`](llms-full.txt)。

---

## 哪些科学发现真正与你有关？

**AlphaGenome Atlas** 为人类基因组约 90 亿种可能的单碱基变化预计算了分子影响评分。Genomi 在本地把这些预测直接匹配到*你*实际携带的 DNA 上。

1. **选择 GRCh38 AVI 数据源**。运行 `genomi install --alphagenome-avi-source official` 分段读取官方 ZIP（约 88.5 GB），或用 `--alphagenome-avi-source huggingface` 安装[第三方 VCF 镜像](docs/sources-and-libraries.md)（约 75.8 GB）。常规更新不会自动下载 AVI。
2. **全基因组本地离线匹配**（`variant.match_effect_predictions`）：支持多核 50 Mb Tabix 亚染色体分片并行与按染色体断点续传。
3. **只保存与你相关的紧凑个人预测库**：生成后即使删除 88.5 GB 公共大文件，仍可随时离线查询。
4. **多轴离线组合筛选**（`variant.query_effect_predictions`）：亚秒级组合 AVI 分值、测序质量、GENCODE 编码/UTR/内含子结构、ENCODE cCRE 调控元件、gnomAD v4.1 基因约束（LOEUF/pLI）、本地 ClinVar 匹配与本地人群频率。
5. **全链路自动打通**：已生成的个人预测会自动出现在 `variant.resolve`、`variant.gather_allele_context`、`active_genome_index.summarize`、`rare_variants.triage_candidates` 以及 `evidence_updates` 中。

> 你可以这样问 Agent：
> - *帮我找出我身上测序质量可靠、落在高约束基因（`LOEUF <= 0.35`）或 ENCODE 调控元件上、`AVI PHRED >= 20` 且目前 ClinVar 尚未收录的变异。*
> - *更新到最新一版 AlphaGenome AVI 后，我的高影响预测里哪些位点发生了显著变化？*

支持 GRCh38 核基因组单核苷酸变异的预计算 AlphaGenome AVI 评分，并在每条预测旁显式保留复合模型依赖（AlphaMissense 与 gnomAD v4.1 频率标签）。

---

## 什么是 Active Genome Index（AGI）？

**Active Genome Index（AGI）** 把同一个人的多份 DNA 文件整理成一份紧凑、可检索的本地数据库——Agent 可以直接查基因型、覆盖度与保留读段，无需反复打开庞大的原始文件。*（在一份 5 文件 WGS 示例中，**51.20 GB** 被索引为 **8.32 GB**。）*

```text
小变异 (VCF/gVCF) ───┐
拷贝数变异 (CNV)  ───┤
结构变异 (SV)     ───┼──▶ Active Genome Index (AGI)
FASTQ · Read 1    ───┤          紧凑本地数据库
FASTQ · Read 2    ───┘               │
                                     ├── 查位点、基因与可调用性
                                     ├── 离线匹配 ClinVar 与 AlphaGenome AVI
                                     ├── 跨版本追踪解读变化
                                     └── 加密迁移到其他设备
```

- **一次导入，合并校验。** 把同一个人的 VCF、gVCF、CNV、SV、BAM/CRAM 或双端 FASTQ 合并进一份索引，自动检查样本一致性。
- **拔掉硬盘照样查。** 默认 `compact` 模式保留基因型、参考区间、[定向读段证据](docs/targeted-read-review.md)（如 CFTR TG/poly-T 与次要发现位点读段）及[全基因组逐位点计数](docs/agi-storage.zh-CN.md)，体积极为紧凑；选择 `complete` 模式可同时逐字节归档原始文件。
- **明确区分参考型与未测位点。** 高质量 gVCF 参考区间支持参考型结论；仅含变异的 VCF 里缺失的位点会明确标为未评估。
- **原生识别主流交付件：** 23andMe、AncestryDNA、MyHeritage、FamilyTreeDNA、Living DNA、`genome.computer`（`.genome/1.0`）、Nebula Genomics、Dante Labs 与 Sequencing.com。

### 还没自己的 DNA 文件？拿公开数据先试

从 [Personal Genome Project — Harvard Medical School](https://my.pgp-hms.org/public_genetic_data) 下载一份公开交付件（芯片、VCF、gVCF、BAM 或双端 FASTQ），交给 Genomi 即可上手。纯公共遗传学问题不需要个人 DNA 文件。

---

## 同一份 DNA，一年之后

你的 DNA 不变，科学认识持续更新。在[公开 VCF 基准测试](evals/public_vcf/README.md#measured-results)中，对 NIST GIAB 四份 GRCh38 公开样本对比 ClinVar `2025-12-08` 与 `2026-12-08`：

| 公开基因组 | 临床分类发生变化的变异数 |
| --- | ---: |
| HG001 (GRCh38) | 8 |
| HG002 (GRCh38) | 11 |
| HG003 (GRCh38) | 9 |
| HG004 (GRCh38) | 7 |
| **合计** | **35** *（另有 2 条新增匹配、5 条不再匹配）* |

> **35 条解读发生了变化，而 DNA 一个字母都没变。**

通过 `evidence_updates.record_finding_snapshot` 和 `evidence_updates.compare_finding_snapshot`，你可以同时追踪 **ClinVar 与 AlphaGenome AVI** 的跨版本更新——把分类/分值变化、新增覆盖、全局校准漂移与实时测序支持度清晰拆开。

---

## 下一代 AI，可以从你上次停下的地方继续

七月，你调查了家族里的某个性状或一批意义未明的变异；半年后，新论文发表了，ClinVar 和预测模型更新了，你也用上了更强的 AI。新开一个对话，直接问：

> **“距离我们上次检查，有什么新变化？”**

- **每份基因组自带追加式 Journal。** 与基因组文件一起保存，删除时一并清理。观察记录可引用实际执行的工具调用。基因组版本变化、引用的笔记被更正或 `variant.resolve` 返回的受跟踪 ClinVar 记录发生变化时，Journal 会标出需要复核的记录及依赖这些记录的决定。详见[复核范围](skills/journal/SKILL.md#checking-saved-clinvar-evidence)。
- **为长周期研究而生。** 耗时匹配任务通过 `genomi.check_background_job` 实时回报染色体进度；[研究参数](docs/research-parameters.md)可按次调整阈值，无需改动 AGI。
- **跨设备、跨模型无缝延续。** 导出加密 `.agi.age` + `.journal.age` + `.evidence.age`，在新电脑或 Muse 上恢复即可继续研究。

---

## 可以这样问它

在 Claude Code 里用 `/genomi`，在 Codex 里用 `$genomi`。先问点日常的：

> `/genomi` 我的 DNA 对阿尔茨海默病风险怎么说？
>
> `/genomi` 我是快代谢还是慢代谢？
>
> `/genomi` 我乳糖不耐受吗？我喝酒到底好不好？

再扔点重的：

> `/genomi` 准备开始吃 SSRI。带我过一遍我的 CYP2D6 和 CYP2C19 状态，主要指南对剂量怎么说，哪些是初步证据，哪些真的能落地。
>
> `/genomi` 把我吃的每种药都做一遍药物基因组学回顾。指南背书的剂量调整放最前，证据弱的信号放第二位，超出范围的明说。
>
> `/genomi` 根据我的 HPO 表型词条做一份罕见病候选初筛，把 ClinVar 断言、基因约束、本地 AVI 预测和覆盖度缺口分别呈现。

或者做开放式研究、隔一段时间回来接着查：

> `/genomi` 离线找出我身上 `AVI PHRED >= 20`、位于高约束基因（`LOEUF <= 0.35`）或 ENCODE 调控元件内、且 ClinVar 尚未收录的 SNV，检索 PubMed 与功能扰动证据，把未解问题记入 Journal。
>
> `/genomi` 接着上次的白内障调查往下做——顺便看看 ClinVar 和 AlphaGenome AVI 距离上次基线有什么新变化。

---

## 为什么要做 Genomi

一个人的基因组体量实在太大：30 亿个碱基对、2 万多个基因、数百万个变异。实验室一辈子盯一个基因，静态 PDF 报告把成千上万条信息压成一行字，再厉害的医生也没法把它们全装在脑子里。

我们做 Genomi，是给自己用，也给家人用——做一个私有工作空间，让 AI Agent 把依据亮出来，把个人观测、模型预测与临床断言分开摆，留下一份能跟着 AI 和生命科学一起不断增值的记录。

---

## 性能表现

**索引构建提速 3.67× · 批量区间查询提速 16.45× · 重复基因查询提速 24.17×**

<details>
<summary>展开完整前后对比耗时表</summary>

| 操作 | 优化前 | 优化后 | 提速 |
| --- | ---: | ---: | ---: |
| 索引构建 | 295.64 s | 80.65 s | **3.67×** |
| 单变异查询 | 3.834 s | 0.876 s | **4.38×** |
| 索引摘要 | 5.892 s | 1.274 s | **4.62×** |
| ClinVar 候选生成 | 176.94 s | 19.96 s | **8.87×** |
| 首次基因查询 | 29.30 s | 3.242 s | **9.04×** |
| 8 次连续查询 | 127.84 s | 9.952 s | **12.85×** |
| 100 次区间查询 | 2.844 s | 0.173 s | **16.45×** |
| 重复基因查询 | 22.93 s | 0.949 s | **24.17×** |

</details>

另见可复现公开基准：[GIAB 公开 VCF 评测](evals/public_vcf/README.md) 与 [架构实测记录](docs/architecture-audit/measurements.md)。

---

## 隐私与证据体系

Genomi 将四层信息清晰分开，让每一条回答都有据可查：

1. **个人基因组观测** — 基因型、合子性、深度、GQ、站点 `FILTER` 与样本 `FORMAT/FT`、读段面板与可调用性。
2. **计算模型预测** — AlphaGenome AVI、AlphaMissense、LOFTEE 与 gnomAD 基因约束，附明确适用范围与依赖元数据。
3. **公共与临床证据** — ClinVar 断言、人群频率、GWAS、HPO、GenCC、药物基因组指南、通路、ENCODE cCRE 及 PubMed/ClinicalTrials/openFDA 原生检索记录。
4. **Agent 研究记忆** — 追加式 Journal 观察、假设与未解问题。

**架构级隐私：**
- 原始基因组文件留在运行 Genomi 的主机上（本机，或 Muse 对应的私有云端主机）。
- 读取已有 AGI 或其 Journal 必须经本次会话显式授权。
- 全基因组匹配与查询（`clinvar.match_variants`、`variant.match_effect_predictions`、`variant.query_effect_predictions`）100% 离线运行。
- 在线公共适配器仅查询明确的公共目标（rsID、基因、药物或疾病）。

---

## 兼容宿主与开发者入口

| 宿主家族 | 连接方式 |
| --- | --- |
| Claude Code | MCP server + Genomi skills |
| Codex CLI | MCP server + Genomi skill |
| OpenCode、OpenClaw、Hermes | MCP server + 宿主 skill（支持时） |
| Cursor、Gemini CLI、Cline、Goose、Roo Code、Windsurf、Claude Desktop | MCP server（`genomi serve` 走 stdio） |

- **公共库清单、AlphaGenome AVI 配置、手动 MCP 安装与 ClinVar 索引压缩：** [`docs/sources-and-libraries.md`](docs/sources-and-libraries.md)
- 使用 `genomi.Callsets` 和 `genomi.GenotypePanel` [在 Python 中对比 VCF 和 BED 文件，或读取多样本基因型矩阵](docs/python.md)。
- **本地 Python 组合边界（`genomi.tables.GenomeTables`、`genomi.analysis.analyze`）与架构审计：** [`docs/architecture-audit/README.md`](docs/architecture-audit/README.md)
- **评测与基准：** [个人研究评测](evals/personal_research.md) · [跨版本对比评测](evals/longitudinal_research.md) · [公开 VCF 基准](evals/public_vcf/README.md) · [评分审计](evals/score_sensitivity.md) · [工具评测](evals/tooling.md)

---

## 状态

> [!WARNING]
> **实验阶段，仅作研究与信息参考用途。**
> Genomi 不是诊断设备，不能替代专业医生的临床判断。

## 许可证

本项目采用 [Apache License 2.0](LICENSE) 开源。

## 引用

如果在研究、论文、报告、基准测试、演示或衍生工具中使用了 Genomi，请引用 [CITATION.cff](CITATION.cff)：

```bibtex
@software{genomi2026,
  title = {Genomi: A Local Genomics Harness for AI Agents},
  author = {Zeng, Mingde and Zhou, Hongjian and Liu, Fenglin and Wu, Jinge},
  year = {2026},
  url = {https://www.genomiagent.com/},
  version = {0.1.0}
}
```

## 参与贡献与致谢

欢迎提交 Issue 与 Pull Request；反馈问题时请附上基因组源格式、操作名称与返回的结构化错误信封。

感谢 [Personal Genome Project — Harvard Medical School](https://my.pgp-hms.org/public_genetic_data) 公开遗传学数据目录对 Genomi 原生多厂商格式验证的支持，同时感谢 [GBrain](https://github.com/garrytan/gbrain) 在基于来源与记忆的 Agent 系统设计上提供的启发。
