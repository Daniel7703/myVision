# Design

## Context

本变更只涉及规格文档、前端翻译资源和本地开发工具，不改变运行时行为，因此按零能力变更处理，在 `.openspec.yaml` 设置 `skip_specs: true`。当前严格规格校验指出 6 个能力缺少有效 Purpose（5 个保留归档占位文本，`tracked-targets` 的 Purpose 少于 50 字符）；简体中文配置翻译缺少英文资源中已新增的 60 个键；项目约定的 ruff 未安装在本地虚拟环境中。

## Goals / Non-Goals

**Goals:**

- 让全部主规格通过 `openspec validate --specs --strict`。
- 补齐 `zh-CN/config/global.json` 相对于英文资源的缺失键，并保持键层级一致。
- 让本地开发环境可以执行 AGENTS.md 规定的 ruff 格式化与 lint 命令。

**Non-Goals:**

- 不翻译其他语言或补齐与本次配置键无关的既有语言缺口。
- 不修改任何后端、前端运行时逻辑或依赖清单。
- 不把 ruff 加入生产镜像或运行时依赖。

## Decisions

- **直接编辑主规格的 `## Purpose`**：严格校验提示 delta 中的 Purpose 只在新建能力时生效，无法替换主规格已有的占位段。因此逐个打开 6 个主规格，根据现有需求内容写 1 到 2 句中文 Purpose，不改变任何需求条目。替代方案是新建 delta spec，但本变更不改变行为，直接修正文档更准确。
- **以英文 `config/global.json` 为键集合基准补齐简体中文**：用脚本递归比较两份 JSON 的路径集合，找出缺失键并只追加翻译，不重排、不覆盖已有译文。翻译沿用配置界面现有中文术语，例如 `chat.artifacts.*`、`phone_camera.public_url.*`。替代方案是修改 i18n 校验允许缺失键，但会掩盖本地化缺口。
- **只在本地开发环境安装 ruff**：使用项目现有 `.venv`（例如 `.venv/bin/pip install ruff`）安装工具并用 `ruff format --check myVision/`、`ruff check myVision/` 验证，不修改 `pyproject.toml` 中已有配置，也不加入运行时依赖。若仓库没有统一的开发依赖清单，则在开发文档中记录安装命令与验证结果，而不强行引入新的包管理配置。

## Risks / Trade-offs

- [中文翻译与英文源后续漂移] → 变更完成后运行前端 i18n 校验，后续新增配置键继续按同一基准同步。
- [ruff 版本与团队成员环境不一致造成格式差异] → 记录本地安装版本，仅使用项目已有 `pyproject.toml` 配置执行检查，不修改格式规则。
- [Purpose 描述与既有需求脱节] → 写 Purpose 前先读取各规格的需求标题与场景，只做概括性说明，不改动需求正文。

## Migration Plan

无运行时迁移。文档与翻译变更可直接提交；如发现翻译或 Purpose 描述不合适，回滚对应文本即可。开发环境安装 ruff 仅影响本地工具链，不影响部署产物。
