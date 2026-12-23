# Tasks

## 1. 核对规格与已实现行为

- [x] 1.1 对照 `myVision/config/phone_camera.py` 的 `public_url` 校验和 `myVision/phone_camera/urls.py` 的候选解析逻辑，逐条核对新增的 `phone-camera` delta 要求；验证方式：确认五个 Requirement 均能在实现中找到对应分支，无未记录行为或错误描述
- [x] 1.2 对照 `myVision/api/phone_camera.py` 的 `_interface_port` 和 `_pairing_response` 核对响应字段、状态枚举和端口选择要求；验证方式：确认响应字段与 `pairing_url`、`pairing_url_status`、`pairing_url_options` 一致
- [x] 1.3 对照 `docs/docs/configuration/phone_camera.md` 和 `web/src/components/settings/phone/PhonePairingPanel.tsx` 核对路径前缀、代理头、回环排除、手动 HTTPS 输入和按钮禁用行为；验证方式：确认规格描述与文档及界面行为无冲突

## 2. 验证规格与现有测试

- [x] 2.1 运行 OpenSpec 严格校验确认本变更规格合法；验证方式：执行 `/home/peng/.nvm/versions/node/v22.22.3/bin/openspec validate spec-phone-camera-pairing-address --strict` 通过
- [x] 2.2 运行现有配对地址相关测试确认规格有测试覆盖基础；验证方式：执行 `python3 -u -m unittest myVision.test.test_phone_camera_urls myVision.test.test_phone_camera_config` 通过
- [x] 2.3 确认本变更未修改运行时代码、测试或文档；验证方式：检查变更目录外没有因本变更产生的文件修改

## Workflow follow-up

- 归档本 change 并将 delta 合并到 `openspec/specs/phone-camera/spec.md`。
- 归档后运行 `openspec validate --specs` 和 `openspec validate --specs --strict` 确认主规格通过。
