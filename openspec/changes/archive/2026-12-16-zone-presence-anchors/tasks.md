# Tasks

## 1. 后端配置与区域判定

- [x] 1.1 在 `myVision/config/camera/zone.py` 为 `ZoneConfig` 增加 `anchors` 与 `require_all_anchors` 字段、默认值、英文 title/description 及空列表/重复/未知/类型错误校验，验证 `myVision/test/test_zone_config.py` 通过
- [x] 1.2 在 `myVision/track/tracked_object.py` 实现七种锚点坐标计算与任一/全部锚点成员判定，并接入现有区域状态、过滤、速度、停留与调试占用流程，验证区域判定与跟踪对象测试通过

## 2. 前端与配置翻译

- [x] 2.1 更新 `web/src/types/frigateConfig.ts`、`web/src/types/canvas.ts` 与 `ZoneEditPane.tsx` 的类型、zod 默认值/校验、锚点多选和全部锚点开关，并在中英文 `views/settings.json` 补充国际化文案，验证 `npm exec tsc -- --noEmit`、目标文件 eslint 与 JSON 解析通过
- [x] 2.2 运行 `python3 generate_config_translations.py` 生成英文配置翻译，并同步 `web/public/locales/zh-CN/config/cameras.json` 中 zone 字段中文文案，验证中英文配置均包含 `anchors` 与 `require_all_anchors` 且 diff 仅含预期文件

## 3. 文档与集成验证

- [x] 3.1 更新 `docs/docs/configuration/zones.md` 说明锚点名称、默认值、任一/全部语义和配置示例，验证文档包含全部锚点枚举与新字段示例
- [x] 3.2 运行区域配置、跟踪对象、调试叠加与相机配置相关后端测试及改动 Python 的 Ruff 检查，并确认前端类型检查和 lint 通过

## Workflow follow-up

- 在评审和验证通过后归档该 change。
- 验证归档后规格同步结果。
