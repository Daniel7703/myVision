import type { SectionConfigOverrides } from "./types";

const framePrivacy: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/frame_privacy",
    fieldOrder: [
      "enabled",
      "kind",
      "params",
      "surfaces",
      "extend_to_recording",
      "extend_to_detection",
      "max_fps",
      "regions",
    ],
    // Every field is read when the transform is built at startup, so any
    // change to the section needs a restart.
    restartRequired: [
      "enabled",
      "kind",
      "params",
      "surfaces",
      "extend_to_recording",
      "extend_to_detection",
      "max_fps",
      "regions",
    ],
    // The camera page marks the fields it overrides and can restore single
    // fields to the global default.
    showFieldOverrides: true,
    // The transform pipeline has no hot update, so saves never carry an
    // update topic.
    sendUpdateTopic: false,
    uiSchema: {
      // The custom field mounted on `params` renders the kind together with
      // the parameters it declares. The schema field for `kind` is hidden
      // through the uiSchema rather than `hiddenFields`, because hidden
      // fields are stripped from the section data the field reads and writes.
      kind: { "ui:widget": "hidden" },
      params: {
        "ui:field": "FramePrivacyKindField",
        "ui:options": { label: false, suppressDescription: true },
      },
      // The region enums reuse the labels the standalone page already had.
      regions: {
        mode: {
          "ui:options": { enumI18nPrefix: "framePrivacy.regions" },
        },
        no_region_fallback: {
          "ui:options": { enumI18nPrefix: "framePrivacy.fallback" },
        },
        // The status area belongs after the last field of the section.
        "ui:after": { render: "FramePrivacyStatus" },
      },
    },
  },
};

export default framePrivacy;
