import type { SectionConfigOverrides } from "./types";

const notificationChannels: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/notification_channels",
  },
  global: {
    uiSchema: {
      // Every event type under `routes` holds a list of route rules, so the
      // wildcard reaches each event type and `items` reaches the rule fields.
      "routes.*": {
        items: {
          action: {
            "ui:options": { enumI18nPrefix: "notificationChannels.action" },
          },
        },
      },
    },
  },
};

export default notificationChannels;
