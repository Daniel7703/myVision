# Tasks

## 1. 数据模型与输入加载

- [x] 1.1 创建 `testing-scripts/detection_evaluation/` 包（数据模型、数据集、预测、指标、报告、核对图与 CLI 模块）和入口 `testing-scripts/detection_eval.py`，验证 `PYTHONPATH=testing-scripts .venv/bin/python testing-scripts/detection_eval.py --help` 可正常输出帮助
- [x] 1.2 实现统一内部数据模型及 YOLO、COCO 真值加载，校验缺失图片、越界框、重复图片、未知类别与格式错误，验证 `testing-scripts/tests/test_detection_evaluation_data.py` 通过
- [x] 1.3 实现标准化预测 JSON 加载与匹配校验，拒绝未知图片、重复图片项、未知类别、非有限值、非法框和非法分数，验证 `testing-scripts/tests/test_detection_evaluation_predictions.py` 通过

## 2. 指标计算

- [x] 2.1 实现置信度过滤、同类别优先的贪心匹配、跨类误匹配统计、整体与按类别 P/R/F1 及零分母处理，验证 `testing-scripts/tests/test_detection_evaluation_metrics.py` 的匹配与 P/R/F1 用例通过
- [x] 2.2 实现 COCO 风格 mAP@0.5、mAP@0.75、mAP@0.5:0.95（每图前 100 个预测、101 点插值、无真值类别规则），验证 `testing-scripts/tests/test_detection_evaluation_metrics.py` 的 mAP 用例通过
- [x] 2.3 实现混淆矩阵（含背景行列）和 small/medium/large 面积分桶召回与误检统计，验证 `testing-scripts/tests/test_detection_evaluation_metrics.py` 的混淆矩阵与分桶用例通过

## 3. 报告、核对图与 CLI

- [x] 3.1 实现固定格式的确定性 JSON 报告和 Markdown 摘要，验证 `testing-scripts/tests/test_detection_evaluation_report.py` 中重复运行结果一致且无 NaN/Infinity 文本
- [x] 3.2 实现可选 OpenCV 预测/真值核对图输出，区分 TP、FP、FN 与类别混淆且不修改输入数据，验证 `testing-scripts/tests/test_detection_evaluation_report.py` 的图像输出与源文件不变用例通过
- [x] 3.3 完成 CLI 参数、错误累计与失败退出、输出目录写入及使用说明文档 `docs/docs/development/detection_evaluation.md`，验证 `testing-scripts/tests/test_detection_evaluation_cli.py` 全部通过且 `PYTHONPATH=testing-scripts .venv/bin/python -m unittest discover -s testing-scripts/tests -p 'test_detection_evaluation*.py'` 通过

## 4. Web UI/API 入口

- [x] 4.1 将评估核心迁移到 `myVision/detection_evaluation/` 并保留 `testing-scripts/detection_eval.py` CLI 入口，适配 imports 与路径，验证 42 个评估测试通过。
- [x] 4.2 新增仅管理员可用的 `POST /detection-evaluation/run` API，安全解压并校验 YOLO/COCO 数据集、预测 JSON、阈值与核对图选项，验证 `test_http_detection_evaluation.py` 5 个测试通过。
- [x] 4.3 新增 Settings 离线检测评估页面、API 客户端、类型、菜单注册、上传表单、结果展示、报告下载与错误提示，验证 TypeScript 与 ESLint 检查通过。
- [x] 4.4 补充 en/zh 翻译、`docs/docs/development/detection_evaluation.md` 的 Web UI/API 章节与 OpenAPI `docs/static/frigate-api.yaml`，验证 `i18n:extract:ci` 与 `generate_api_auth_spec.py --check` 通过。
- [x] 4.5 完成回归验证（42 个核心测试 + 5 个 API 测试、Ruff、前端检查、`git diff --check`）并重启服务确认页面与 API 可用。

## Workflow follow-up

- 在评审和验证通过后归档该 change。
- 验证归档后规格同步结果。
