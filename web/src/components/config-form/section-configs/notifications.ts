import type { SectionConfigOverrides } from "./types";

const notifications: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/notifications",
    restartRequired: [],
    fieldOrder: ["enabled", "email"],
    fieldGroups: {},
    hiddenFields: ["enabled_in_config"],
    advancedFields: ["ttl"],
    fieldMessages: [
      {
        key: "profile-base-notifications-disabled",
        field: "enabled",
        messageKey: "configMessages.notifications.profileBaseDisabled",
        severity: "warning",
        position: "after",
        condition: (ctx) =>
          !!ctx.profileName &&
          ctx.formData?.enabled === true &&
          !Object.values(ctx.fullConfig.cameras).some(
            (camera) =>
              camera.enabled_in_config &&
              camera.notifications.enabled_in_config,
          ),
      },
      {
        key: "notifications-ttl-delay",
        field: "ttl",
        messageKey: "configMessages.notifications.ttlDelay",
        severity: "warning",
        position: "after",
        condition: (ctx) => ctx.formData?.ttl === "reliable",
      },
    ],
  },
  global: {
    uiSchema: {
      "ui:before": { render: "NotificationsSettingsExtras" },
      enabled: { "ui:widget": "hidden" },
      email: { "ui:widget": "hidden" },
      ttl: { "ui:options": { enumI18nPrefix: "notificationTtl" } },
      cooldown: { "ui:widget": "hidden" },
      enabled_in_config: { "ui:widget": "hidden" },
      // The per-camera selection is edited by the channel column of the
      // notification settings extras, not by the generic form.
      channels: { "ui:widget": "hidden" },
    },
  },
  camera: {
    hiddenFields: ["enabled_in_config", "email", "ttl"],
    // Hidden through the uiSchema on purpose: a hidden field is stripped from
    // the saved base, so "select all" could no longer delete a saved
    // selection.
    uiSchema: {
      channels: { "ui:widget": "hidden" },
    },
  },
};

export default notifications;
