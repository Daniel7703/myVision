# Tasks

## 1. 本地化机制

- [x] 1.1 明确配置枚举本地化前缀规范与语言 key 结构。
- [x] 1.2 为 `SelectWidget` 增加缺失 key 的英文回退与显式 opt-out 支持。
- [x] 1.3 统一 `recordExportChapters` 等现有枚举的中文术语。

## 2. 翻译覆盖与检查

- [x] 2.1 补齐当前所有受支持语言的配置枚举翻译或标记允许回退项。
- [x] 2.2 增加枚举本地化覆盖检查脚本/测试并接入 `npm run lint` 或 CI。
- [x] 2.3 从配置 schema 与 section configs 检查未配置前缀的枚举字段。
- [x] 2.4 增加配置表单语言切换与枚举显示的组件/E2E 测试。

## 3. 文档与验证

- [x] 3.1 更新配置与翻译贡献文档。
- [x] 3.2 运行 prettier、tsc、eslint、i18n 检查与相关测试。
- [x] 3.3 用 Playwright 验证中英文界面枚举选项显示本地化标签。
