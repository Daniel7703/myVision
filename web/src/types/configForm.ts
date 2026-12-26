import type { TFunction } from "i18next";
import type { RendererComponent } from "@/components/config-form/sectionExtras/registry";
import { CameraConfig, FrigateConfig } from "@/types/frigateConfig";

export type JsonPrimitive = string | number | boolean | null;

export type JsonValue = JsonPrimitive | JsonObject | JsonArray;

export interface JsonObject {
  [key: string]: JsonValue;
}

export type JsonArray = JsonValue[];

export type ConfigSectionData = JsonObject;

export type HiddenFieldContext = {
  fullConfig: FrigateConfig;
  fullCameraConfig?: CameraConfig;
  level: "global" | "camera" | "replay";
  cameraName?: string;
  // Saved form data for the current section/scope (i.e. rawFormData in
  // BaseSection.tsx). Not the user's in-flight RJSF edits. Optional because
  // most hidden-field callsites compute patterns without a specific section
  // value on hand; resolvers fall back to fullCameraConfig / fullConfig.
  formData?: ConfigSectionData;
};

export type HiddenFieldEntry = string | ((ctx: HiddenFieldContext) => string[]);

/** Per-field camera-vs-global override status for sections that opt in */
export type FieldOverrideStatus = {
  /** Whether the value shown for the field differs from the global default */
  isOverridden: boolean;
  /** The global default value at this path */
  globalValue?: JsonValue;
  /** The value currently shown in the form at this path */
  cameraValue?: JsonValue;
};

export type FieldOverrideContext = {
  getStatus: (fieldPath: Array<string | number>) => FieldOverrideStatus;
  restore: (fieldPath: Array<string | number>) => void;
};

export type ConfigFormContext = {
  level?: "global" | "camera";
  cameraName?: string;
  /** Config section being edited, e.g. "audio" or "review". */
  sectionPath?: string;
  globalValue?: JsonValue;
  cameraValue?: JsonValue;
  overrides?: JsonValue;
  hasChanges?: boolean;
  extraHasChanges?: boolean;
  setExtraHasChanges?: (hasChanges: boolean) => void;
  formData?: JsonObject;
  /** Key order of each ordered map, so reorders re-render fields */
  orderedMapsKeyOrder?: string[][];
  pendingDataBySection?: Record<string, ConfigSectionData>;
  onPendingDataChange?: (
    sectionKey: string,
    cameraName: string | undefined,
    data: ConfigSectionData | null,
  ) => void;
  baselineFormData?: JsonObject;
  hiddenFields?: string[];
  onFormDataChange?: (data: ConfigSectionData) => void;
  fullCameraConfig?: CameraConfig;
  fullConfig?: FrigateConfig;
  i18nNamespace?: string;
  sectionI18nPrefix?: string;
  sectionDocs?: string;
  fieldDocs?: Record<string, string>;
  restartRequired?: string[];
  requiresRestart?: boolean;
  t?: TFunction;
  renderers?: Record<string, RendererComponent>;
  isProfile?: boolean;
  /**
   * Per-field override status and restore, provided by sections that opt in
   * with `showFieldOverrides` (camera level only)
   */
  fieldOverride?: FieldOverrideContext;
};
