import i18n from "@/utils/i18n";
import type { SectionConfigOverrides } from "./types";

const review: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/review",
    messages: [
      {
        key: "record-disabled",
        messageKey: "configMessages.review.recordDisabled",
        runtimeOverride: {
          section: "record",
          messageKey: "configMessages.review.recordRuntimeDisabled",
        },
        severity: "warning",
        condition: (ctx) => {
          if (ctx.level === "camera" && ctx.fullCameraConfig) {
            return ctx.fullCameraConfig.record.enabled === false;
          }
          return ctx.fullConfig.record?.enabled === false;
        },
      },
      {
        key: "detect-disabled",
        messageKey: "configMessages.review.detectDisabled",
        runtimeOverride: {
          section: "detect",
          messageKey: "configMessages.review.detectRuntimeDisabled",
        },
        severity: "info",
        condition: (ctx) => {
          if (ctx.level === "camera" && ctx.fullCameraConfig) {
            return ctx.fullCameraConfig.detect?.enabled === false;
          }
          return false;
        },
      },
    ],
    fieldMessages: [
      {
        key: "detections-all-non-alert",
        field: "detections.labels",
        messageKey: "configMessages.review.allNonAlertDetections",
        severity: "info",
        position: "after",
        condition: (ctx) => {
          const labels = (
            ctx.formData?.detections as Record<string, unknown> | undefined
          )?.labels;
          return !Array.isArray(labels) || labels.length === 0;
        },
      },
      {
        key: "genai-no-descriptions-provider",
        health: (ctx) =>
          (ctx.formData as { genai?: { enabled?: boolean } })?.genai
            ?.enabled === true,
        field: "genai.enabled",
        messageKey: "configMessages.objects.genaiNoDescriptionsProvider",
        severity: "warning",
        position: "before",
        condition: (ctx) => {
          const providers = ctx.fullConfig.genai;
          if (!providers || Object.keys(providers).length === 0) return true;
          return !Object.values(providers).some((agent) =>
            agent.roles?.includes("descriptions"),
          );
        },
      },
      {
        key: "fast-triage-no-descriptions-provider",
        health: (ctx) =>
          (
            ctx.formData as {
              genai?: { fast_triage?: { enabled?: boolean } };
            }
          )?.genai?.fast_triage?.enabled === true,
        field: "genai.fast_triage.enabled",
        messageKey: "configMessages.review.fastTriageNoDescriptionsProvider",
        severity: "warning",
        position: "before",
        condition: (ctx) => {
          const providers = ctx.fullConfig.genai;
          if (!providers || Object.keys(providers).length === 0) return true;
          return !Object.values(providers).some((agent) =>
            agent.roles?.includes("descriptions"),
          );
        },
      },
      {
        key: "genai-image-source-recordings-record-disabled",
        health: true,
        field: "genai.image_source",
        messageKey:
          "configMessages.review.genaiImageSourceRecordingsRecordDisabled",
        runtimeOverride: {
          section: "record",
          messageKey:
            "configMessages.review.genaiImageSourceRecordingsRecordRuntimeDisabled",
        },
        severity: "warning",
        position: "after",
        condition: (ctx) => {
          const genai = ctx.formData?.genai as
            Record<string, unknown> | undefined;
          if (genai?.image_source !== "recordings") return false;
          if (ctx.level === "camera" && ctx.fullCameraConfig) {
            return ctx.fullCameraConfig.record?.enabled === false;
          }
          return ctx.fullConfig.record?.enabled === false;
        },
      },
    ],
    fieldDocs: {
      "alerts.labels": "/configuration/review/#alerts-and-detections",
      "detections.labels": "/configuration/review/#alerts-and-detections",
      genai: "/configuration/genai/genai_review",
      "genai.fast_triage":
        "/configuration/genai/genai_review#fast-behavior-triage",
      "genai.image_source": "/configuration/genai/genai_review#image-source",
      "genai.frame_mode": "/configuration/genai/genai_review#frame-mode",
      "genai.additional_concerns":
        "/configuration/genai/genai_review#additional-concerns",
    },
    restartRequired: [],
    customValidate: (formData, errors) => {
      const fastTriage = (
        formData as {
          genai?: {
            fast_triage?: Record<string, unknown>;
          };
        }
      )?.genai?.fast_triage;

      if (!fastTriage) {
        return errors;
      }

      const fastTriageErrors = (
        errors as {
          genai?: {
            fast_triage?: Record<
              string,
              { addError?: (message: string) => void } | undefined
            >;
          };
        }
      )?.genai?.fast_triage;

      const validateRange = (
        field: "interval" | "max_attempts" | "model_timeout",
        min: number,
        max: number,
        message: string,
      ) => {
        const value = fastTriage[field];

        if (value === undefined || value === null) {
          return;
        }

        if (
          typeof value !== "number" ||
          !Number.isInteger(value) ||
          value < min ||
          value > max
        ) {
          fastTriageErrors?.[field]?.addError?.(message);
        }
      };

      validateRange(
        "interval",
        1,
        3600,
        i18n.t("cameraReview.fastTriage.intervalError", {
          ns: "views/settings",
        }),
      );
      validateRange(
        "max_attempts",
        1,
        20,
        i18n.t("cameraReview.fastTriage.maxAttemptsError", {
          ns: "views/settings",
        }),
      );
      validateRange(
        "model_timeout",
        1,
        60,
        i18n.t("cameraReview.fastTriage.modelTimeoutError", {
          ns: "views/settings",
        }),
      );

      return errors;
    },
    fieldOrder: [
      "alerts",
      "detections",
      "genai",
      "genai.enabled",
      "genai.fast_triage",
      "genai.fast_triage.enabled",
      "genai.fast_triage.prompt",
      "genai.fast_triage.required_zones",
      "genai.fast_triage.interval",
      "genai.fast_triage.max_attempts",
      "genai.fast_triage.model_timeout",
      "genai.fast_triage.notify",
    ],
    fieldGroups: {},
    hiddenFields: [
      "enabled_in_config",
      "alerts.enabled_in_config",
      "detections.enabled_in_config",
      "genai.enabled_in_config",
      "genai.fast_triage.enabled_in_config",
    ],
    advancedFields: [],
    uiSchema: {
      alerts: {
        "ui:before": { render: "CameraReviewStatusToggles" },
        labels: {
          "ui:widget": "reviewLabels",
          "ui:options": {
            suppressMultiSchema: true,
          },
        },
        required_zones: {
          "ui:widget": "hidden",
        },
      },
      detections: {
        labels: {
          "ui:widget": "reviewLabels",
          "ui:options": {
            suppressMultiSchema: true,
          },
        },
        required_zones: {
          "ui:widget": "hidden",
        },
      },
      genai: {
        fast_triage: {
          "ui:options": {
            defaultOpen: true,
          },
          required_zones: {
            "ui:widget": "hidden",
          },
          interval: {
            "ui:widget": "number",
            "ui:options": {
              size: "xs",
            },
          },
          max_attempts: {
            "ui:widget": "number",
            "ui:options": {
              size: "xs",
            },
          },
          model_timeout: {
            "ui:widget": "number",
            "ui:options": {
              size: "xs",
            },
          },
          prompt: {
            "ui:widget": "fastTriagePromptTextarea",
            "ui:options": {
              size: "full",
              splitLayout: false,
            },
          },
        },
        additional_concerns: {
          "ui:widget": "ArrayAsTextWidget",
          "ui:options": {
            size: "full",
            multiline: true,
          },
        },
        activity_context_prompt: {
          "ui:widget": "activityPromptTextarea",
          "ui:options": {
            size: "full",
            rows: 8,
            splitLayout: false,
          },
        },
        image_source: {
          "ui:options": {
            enumI18nPrefix: "review.imageSource",
          },
        },
        frame_mode: {
          "ui:options": {
            enumI18nPrefix: "review.frameMode",
          },
        },
        activity_context_templates: {
          additionalProperties: {
            "ui:widget": "activityPromptTextarea",
            "ui:options": {
              rows: 8,
              size: "full",
              additionalPropertyLayout: "stacked",
              additionalPropertyKeyLabel:
                "configForm.additionalProperties.sceneNameLabel",
              additionalPropertyKeyPlaceholder:
                "configForm.additionalProperties.sceneNamePlaceholder",
              additionalPropertyValueLabel:
                "configForm.additionalProperties.contextPromptLabel",
            },
          },
        },
        activity_context: {
          "ui:options": {
            enumI18nPrefix: "review.activityContext",
            enumI18nOptional: true,
          },
        },
        preferred_language: {
          "ui:options": {
            enumI18nPrefix: "review.preferredLanguage",
            enumI18nOptional: true,
          },
        },
        response_style: {
          "ui:options": {
            enumI18nPrefix: "review.responseStyle",
          },
        },
      },
    },
  },
  global: {
    restartRequired: [],
  },
  camera: {
    restartRequired: [],
  },
};

export default review;
