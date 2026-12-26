import i18n from "@/utils/i18n";
import {
  findChannelCredentialProblems,
  getCachedChannelKinds,
} from "../theme/fields/notificationChannelKinds";
import { humanizeKey } from "../theme/utils/i18n";
import type { SectionConfigOverrides } from "./types";

type ValidationNode = {
  __errors?: string[];
  addError?: (message: string) => void;
  [key: string]: unknown;
};

/**
 * Adds a message at a field path of the validation tree. RJSF only creates
 * nodes for keys that exist in the form data, so a path of a removed
 * credential is created as a plain node with its errors.
 */
function addFieldError(
  root: ValidationNode | undefined,
  path: string[],
  message: string,
) {
  if (!root) {
    return;
  }
  let node: ValidationNode = root;
  for (const segment of path) {
    const existing = node[segment];
    if (
      existing !== undefined &&
      existing !== null &&
      typeof existing === "object"
    ) {
      node = existing as ValidationNode;
      continue;
    }
    const created: ValidationNode = { __errors: [] };
    node[segment] = created;
    node = created;
  }
  if (typeof node.addError === "function") {
    node.addError(message);
    return;
  }
  if (!Array.isArray(node.__errors)) {
    node.__errors = [];
  }
  node.__errors.push(message);
}

const credentialLabel = (field: string) =>
  i18n.t(`notificationChannels.credentials.fields.${field}.label`, {
    ns: "views/settings",
    defaultValue: humanizeKey(field),
  });

const notificationChannels: SectionConfigOverrides = {
  base: {
    sectionDocs: "/configuration/notification_channels",
    // Routes, the delivery parameters and the inbound block stay out of the
    // way until they are needed.
    advancedFields: [
      "routes",
      "channels.*.max_attempts",
      "channels.*.queue_size",
      "channels.*.retry_backoff_seconds",
      "channels.*.max_backoff_seconds",
      "channels.*.reference_cache_size",
      "channels.*.inbound",
    ],
    // The backend only marks a channel without a required credential as
    // unavailable, so a save with a missing credential is rejected here.
    customValidate: (formData, errors) => {
      const problems = findChannelCredentialProblems(
        formData,
        getCachedChannelKinds(),
      );
      if (problems.length === 0) {
        return errors;
      }
      const root = errors as unknown as ValidationNode | undefined;
      for (const problem of problems) {
        if (problem.problem === "unknownKind") {
          addFieldError(
            root,
            ["channels", problem.channel, "kind"],
            i18n.t("notificationChannels.validation.unknownKind", {
              ns: "views/settings",
              channel: problem.channel,
              kind: problem.expected ?? "",
              defaultValue:
                "Channel {{channel}} uses the unregistered channel kind {{kind}}.",
            }),
          );
          continue;
        }
        const message =
          problem.problem === "missing"
            ? i18n.t("notificationChannels.validation.missingCredential", {
                ns: "views/settings",
                channel: problem.channel,
                field: credentialLabel(problem.field),
                defaultValue:
                  "Channel {{channel}} is missing the required credential {{field}}.",
              })
            : problem.problem === "undeclared"
              ? i18n.t("notificationChannels.validation.undeclaredCredential", {
                  ns: "views/settings",
                  channel: problem.channel,
                  field: credentialLabel(problem.field),
                  defaultValue:
                    "Channel {{channel}} carries the credential {{field}} that its channel kind does not declare.",
                })
              : i18n.t("notificationChannels.validation.wrongType", {
                  ns: "views/settings",
                  channel: problem.channel,
                  field: credentialLabel(problem.field),
                  defaultValue:
                    "Channel {{channel}} has a value of the wrong type for the credential {{field}}.",
                });
        addFieldError(
          root,
          ["channels", problem.channel, "credentials", problem.field],
          message,
        );
      }
      return errors;
    },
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
      // The kind and its credentials follow the declaration of the kind.
      "channels.*.kind": { "ui:field": "NotificationChannelKindField" },
      "channels.*.credentials": {
        "ui:field": "NotificationChannelCredentialsField",
      },
    },
  },
};

export default notificationChannels;
