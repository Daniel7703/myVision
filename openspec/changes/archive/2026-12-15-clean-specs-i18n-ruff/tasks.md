# Tasks

## 1. 补齐规格 Purpose

- [x] 1.1 根据各自现有需求内容，为 `dev-harness`、`flow-counting`、`genai-config-ui`、`language-settings`、`live-debug-flow-overlay` 五个主规格补写中文 `## Purpose`，替换归档占位文本；验证方式：逐个检查不再包含 `TBD - created by archiving`。
- [x] 1.2 扩写 `tracked-targets` 主规格的 `## Purpose` 至至少 50 个字符，概括目标框选、追踪目标管理、实时命中判定与通知行为；验证方式：该文件 Purpose 不再是过短提示。
- [x] 1.3 运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate --specs --strict`，确认 6 个规格的 Purpose 问题全部消失且全部主规格通过校验。

## 2. 补齐简体中文配置翻译

- [x] 2.1 以 `web/public/locales/en/config/global.json` 为基准递归比较 `web/public/locales/zh-CN/config/global.json`，只追加缺失的 60 个键及其中文译文（包括 `chat.artifacts.*`、`chat.camera_tuning.*`、`chat.harness.*`、`phone_camera.*`），不重排或覆盖已有译文；验证方式：两份 JSON 均可解析，递归路径比较结果无缺失键。
- [x] 2.2 检查新增译文的术语与现有配置界面中文用语一致；验证方式：在 `web/` 下运行 `npm run lint` 通过，并确认 i18n 校验未报告新增问题。

## 3. 本地开发环境补齐 ruff

- [x] 3.1 在仓库 `.venv` 中安装与项目现有配置兼容的 ruff，不修改运行时依赖清单与 `pyproject.toml` 规则；验证方式：`.venv/bin/ruff --version` 正常输出版本号，如仓库已有开发环境说明则补充本地安装命令。
- [x] 3.2 使用项目已有配置执行 `.venv/bin/ruff format --check myVision/` 与 `.venv/bin/ruff check myVision/`，确认命令可正常执行；若发现与本清理项无关的既有差异，记录基线结果且不扩大本变更范围。

## 4. 集成验证

- [x] 4.1 运行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate --specs --strict` 与 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate clean-specs-i18n-ruff --strict --json`，确认规格与当前 change 均通过。
- [x] 4.2 在 `web/` 下运行 `npm run lint` 与 `npx tsc --noEmit`，确认翻译资源改动不影响前端类型检查和 lint。
- [x] 4.3 运行 `git status --short` 检查改动范围，确认仅涉及 6 个规格 Purpose、`zh-CN/config/global.json` 及必要的开发环境说明，无运行时源码改动。

## Workflow follow-up

- 满足项目评审要求后归档本 change，并再次运行规格校验确认归档结果。
- 将本变更与步骤 1、3、4 的 change 一并提交，提交说明中区分交付卫生、规格补齐、实现缺口与清理项。
