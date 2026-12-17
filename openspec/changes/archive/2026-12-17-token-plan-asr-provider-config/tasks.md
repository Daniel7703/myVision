# Tasks

## 1. 配置与协议实现

- [x] 1.1 为 GenAI provider 增加显式转写协议与端点配置字段并保持旧配置兼容。
- [x] 1.2 将 Token Plan/DashScope 与 OpenAI 转写路径统一到可配置协议选择。
- [x] 1.3 保留现有域名/路径兼容回退并记录实际协议选择日志。

## 2. 错误处理与安全

- [x] 2.1 实现转写错误分类，不泄露 API key、headers 或音频内容。
- [x] 2.2 对超时/限流/5xx 增加有限重试与超时预算，对 4xx 快速失败。
- [x] 2.3 增加上层音频管线在转写失败后的恢复与状态处理。

## 3. 测试与文档

- [x] 3.1 扩展 `test_genai_providers.py` 覆盖两种协议、显式配置、legacy fallback 与错误路径。
- [x] 3.2 增加配置解析与文档示例测试。
- [x] 3.3 更新 GenAI 配置文档与 `config.example.yml`。
- [x] 3.4 运行相关后端测试与 ruff 检查。
