// Object Field Template - renders nested object fields with i18n support
import { ADDITIONAL_PROPERTY_FLAG } from "@rjsf/utils";
import type { ObjectFieldTemplateProps } from "@rjsf/utils";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from "@/components/ui/collapsible";
import {
  Children,
  useContext,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { ReactNode } from "react";
import RestartRequiredIndicator from "@/components/indicators/RestartRequiredIndicator";
import { LuChevronDown, LuChevronRight, LuExternalLink } from "react-icons/lu";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { cn } from "@/lib/utils";
import { getTranslatedLabel } from "@/utils/i18n";
import { requiresRestartForFieldPath } from "@/utils/configUtil";
import { useDocDomain } from "@/hooks/use-doc-domain";
import { ConfigFormContext } from "@/types/configForm";
import {
  buildTranslationPath,
  resolveConfigTranslation,
  getChannelInstanceName,
  getDomainFromNamespace,
  getFilterObjectLabel,
  humanizeKey,
  isSubtreeModified,
} from "../utils";
import get from "lodash/get";
import { AddPropertyButton, AdvancedCollapsible } from "../components";
import { AdditionalPropertyRowContext } from "./additionalPropertyRowContext";
import { ChannelInstanceHeaderContext } from "./ChannelInstanceHeaderContext";

/** Shape of the props that RJSF injects into each property element. */
interface RjsfElementProps {
  schema?: { type?: string | string[] };
  uiSchema?: Record<string, unknown> & {
    "ui:widget"?: string;
    "ui:options"?: Record<string, unknown>;
  };
}

export function ObjectFieldTemplate(props: ObjectFieldTemplateProps) {
  const {
    title,
    description,
    properties,
    uiSchema,
    registry,
    schema,
    onAddProperty,
    formData,
    disabled,
    readonly,
  } = props;
  const formContext = registry?.formContext as ConfigFormContext | undefined;

  const overrides = formContext?.overrides;
  const baselineFormData = formContext?.baselineFormData;
  const hiddenFields = formContext?.hiddenFields;
  const fieldPath = props.fieldPathId.path;
  const isRoot = fieldPath.length === 0;
  const restartRequired = formContext?.restartRequired;
  const defaultRequiresRestart = formContext?.requiresRestart ?? true;

  // Strip fields from an object that should be excluded from modification
  // detection: fields listed in hiddenFields (stripped from baseline by
  // sanitizeSectionData) and fields with ui:widget=hidden in uiSchema
  // (managed by custom components, not the standard form).
  const stripExcludedFields = (
    data: unknown,
    path: Array<string | number>,
  ): unknown => {
    if (
      !data ||
      typeof data !== "object" ||
      Array.isArray(data) ||
      data === null
    ) {
      return data;
    }
    const result = { ...(data as Record<string, unknown>) };
    const pathStrings = path.map(String);

    // Strip hiddenFields that match the current path prefix
    if (hiddenFields) {
      for (const hidden of hiddenFields) {
        const parts = hidden.split(".");
        if (
          parts.length === pathStrings.length + 1 &&
          pathStrings.every((s, i) => s === parts[i])
        ) {
          delete result[parts[parts.length - 1]];
        }
      }
    }

    // Strip ui:widget=hidden fields from uiSchema at this level
    if (uiSchema) {
      // Navigate to the uiSchema subtree matching the relative path
      let subUiSchema = uiSchema;
      const relativePath = path.slice(fieldPath.length);
      for (const segment of relativePath) {
        if (
          typeof segment === "string" &&
          subUiSchema &&
          typeof subUiSchema[segment] === "object"
        ) {
          subUiSchema = subUiSchema[segment] as typeof uiSchema;
        } else {
          subUiSchema = undefined as unknown as typeof uiSchema;
          break;
        }
      }
      if (subUiSchema && typeof subUiSchema === "object") {
        for (const [key, propSchema] of Object.entries(subUiSchema)) {
          if (
            !key.startsWith("ui:") &&
            typeof propSchema === "object" &&
            propSchema !== null &&
            (propSchema as Record<string, unknown>)["ui:widget"] === "hidden"
          ) {
            delete result[key];
          }
        }
      }
    }

    return result;
  };

  // Use props.formData (always up-to-date from RJSF) rather than
  // formContext.formData which can be stale in parent templates.
  const checkSubtreeModified = (path: Array<string | number>): boolean => {
    // Compute relative path from this object's fieldPath to get the
    // value from props.formData (which represents this object's data)
    const relativePath = path.slice(fieldPath.length);
    let currentValue =
      relativePath.length > 0 ? get(formData, relativePath) : formData;

    // Strip hidden/excluded fields from the RJSF data before comparing
    // against the baseline (which already has these stripped)
    currentValue = stripExcludedFields(currentValue, path);

    let baselineValue =
      path.length > 0 ? get(baselineFormData, path) : baselineFormData;
    // Also strip hidden/excluded fields from the baseline so that fields
    // managed by custom components (e.g. required_zones with ui:widget=hidden)
    // don't cause false modification detection.
    baselineValue = stripExcludedFields(baselineValue, path);

    return isSubtreeModified(
      currentValue,
      baselineValue,
      overrides,
      path,
      formContext?.formData,
    );
  };

  const hasModifiedDescendants = checkSubtreeModified(fieldPath);
  const defaultOpen = uiSchema?.["ui:options"]?.defaultOpen === true;
  const [isOpen, setIsOpen] = useState(hasModifiedDescendants || defaultOpen);
  const resetKey = `${formContext?.level ?? "global"}::${
    formContext?.cameraName ?? "global"
  }`;
  const lastResetKeyRef = useRef<string | null>(null);

  // Auto-expand collapsible when modifications are detected
  useEffect(() => {
    if (hasModifiedDescendants) {
      setIsOpen(true);
    }
  }, [hasModifiedDescendants]);

  const isCameraLevel = formContext?.level === "camera";
  const effectiveNamespace = isCameraLevel ? "config/cameras" : "config/global";
  const sectionI18nPrefix = formContext?.sectionI18nPrefix;

  const { t, i18n } = useTranslation([
    effectiveNamespace,
    "config/groups",
    "views/settings",
    "common",
  ]);
  const { getLocaleDocUrl } = useDocDomain();
  const objectRequiresRestart = requiresRestartForFieldPath(
    fieldPath,
    restartRequired,
    defaultRequiresRestart,
  );

  const domain = getDomainFromNamespace(formContext?.i18nNamespace);

  const groupDefinitions =
    (uiSchema?.["ui:groups"] as Record<string, string[]> | undefined) || {};
  const disableNestedCard =
    uiSchema?.["ui:options"]?.disableNestedCard === true;
  const disableCollapsible =
    uiSchema?.["ui:options"]?.disableCollapsible === true;
  // The value of an additional property sits next to its key input, so the
  // row stretches the key input while this card is collapsed.
  const additionalPropertyRow = useContext(AdditionalPropertyRowContext);
  const isAdditionalPropertyValue =
    schema != null && ADDITIONAL_PROPERTY_FLAG in schema;
  const isCollapsibleCard = !disableNestedCard && !disableCollapsible;
  useLayoutEffect(() => {
    if (
      !isAdditionalPropertyValue ||
      !isCollapsibleCard ||
      !additionalPropertyRow
    ) {
      return;
    }
    additionalPropertyRow(!isOpen);
    return () => additionalPropertyRow(undefined);
  }, [
    additionalPropertyRow,
    isAdditionalPropertyValue,
    isCollapsibleCard,
    isOpen,
  ]);

  const isHiddenProp = (prop: (typeof properties)[number]) =>
    (prop.content.props as RjsfElementProps).uiSchema?.["ui:widget"] ===
    "hidden";

  const visibleProps = properties.filter((prop) => !isHiddenProp(prop));

  // Check for advanced section grouping
  const advancedProps = visibleProps.filter(
    (p) =>
      (p.content.props as RjsfElementProps).uiSchema?.["ui:options"]
        ?.advanced === true,
  );
  const regularProps = visibleProps.filter(
    (p) =>
      (p.content.props as RjsfElementProps).uiSchema?.["ui:options"]
        ?.advanced !== true,
  );

  const isAudioLabels = uiSchema?.["ui:options"]?.isAudioLabels === true;

  const hasModifiedAdvanced = advancedProps.some((prop) =>
    checkSubtreeModified([...fieldPath, prop.name]),
  );
  const [showAdvanced, setShowAdvanced] = useState(hasModifiedAdvanced);

  // Auto-expand advanced section when modifications are detected
  useEffect(() => {
    if (hasModifiedAdvanced) {
      setShowAdvanced(true);
    }
  }, [hasModifiedAdvanced]);

  useEffect(() => {
    if (lastResetKeyRef.current !== resetKey) {
      lastResetKeyRef.current = resetKey;
      setIsOpen(hasModifiedDescendants || defaultOpen);
      setShowAdvanced(hasModifiedAdvanced);
    }
  }, [resetKey, hasModifiedDescendants, hasModifiedAdvanced, defaultOpen]);
  const { children } = props as ObjectFieldTemplateProps & {
    children?: ReactNode;
  };
  const hasCustomChildren = Children.count(children) > 0;

  // Get the full translation path from the field path
  const fieldPathId = (
    props as { fieldPathId?: { path?: (string | number)[] } }
  ).fieldPathId;
  let propertyName: string | undefined;
  let translationPath: string | undefined;
  const path = fieldPathId?.path;
  const filterObjectLabel = path ? getFilterObjectLabel(path) : undefined;
  const translatedFilterLabel = filterObjectLabel
    ? getTranslatedLabel(filterObjectLabel, isAudioLabels ? "audio" : "object")
    : undefined;
  if (path) {
    translationPath = buildTranslationPath(path, formContext);
    // Also get the last property name for fallback label generation
    for (let i = path.length - 1; i >= 0; i -= 1) {
      const segment = path[i];
      if (typeof segment === "string") {
        propertyName = segment;
        break;
      }
    }
  }

  // Try i18n translation, fall back to schema or original values
  const i18nNs = effectiveNamespace;

  let inferredLabel: string | undefined;
  const channelInstanceName = path
    ? getChannelInstanceName(path, formContext)
    : undefined;
  if (channelInstanceName) {
    // A channel instance is named by the user, so its card shows that name
    // with a generic label instead of the model name from the schema.
    const instanceLabelKey = "notificationChannels.instance.label";
    if (i18n.exists(instanceLabelKey, { ns: "views/settings" })) {
      inferredLabel = t(instanceLabelKey, {
        name: channelInstanceName,
        ns: "views/settings",
      });
    }
  }
  if (!inferredLabel && i18nNs && translationPath) {
    inferredLabel = resolveConfigTranslation(
      i18n,
      t,
      translationPath,
      "label",
      sectionI18nPrefix,
      i18nNs,
    );
  }
  if (!inferredLabel && translatedFilterLabel) {
    inferredLabel = translatedFilterLabel;
  }
  const schemaTitle = schema?.title;
  const fallbackLabel =
    title ||
    schemaTitle ||
    (propertyName ? humanizeKey(propertyName) : undefined);
  inferredLabel = inferredLabel ?? fallbackLabel;

  let inferredDescription: string | undefined;
  if (channelInstanceName) {
    const instanceDescriptionKey = "notificationChannels.instance.description";
    if (i18n.exists(instanceDescriptionKey, { ns: "views/settings" })) {
      inferredDescription = t(instanceDescriptionKey, { ns: "views/settings" });
    }
  }
  if (!inferredDescription && i18nNs && translationPath) {
    inferredDescription = resolveConfigTranslation(
      i18n,
      t,
      translationPath,
      "description",
      sectionI18nPrefix,
      i18nNs,
    );
  }
  const schemaDescription = schema?.description;
  const fallbackDescription =
    (typeof description === "string" ? description : undefined) ||
    schemaDescription;
  inferredDescription = inferredDescription ?? fallbackDescription;

  const pathStringSegments =
    path?.filter((segment): segment is string => typeof segment === "string") ??
    [];
  const fieldDocsKey = translationPath || pathStringSegments.join(".");
  const fieldDocsPath = fieldDocsKey
    ? formContext?.fieldDocs?.[fieldDocsKey]
    : undefined;
  const fieldDocsUrl = fieldDocsPath
    ? getLocaleDocUrl(fieldDocsPath)
    : undefined;

  const channelKindProp = channelInstanceName
    ? visibleProps.find((prop) => prop.name === "kind")
    : undefined;
  const channelKindContent = channelKindProp ? (
    <ChannelInstanceHeaderContext.Provider value={true}>
      {channelKindProp.content}
    </ChannelInstanceHeaderContext.Provider>
  ) : null;
  const bodyRegularProps = channelKindProp
    ? regularProps.filter((prop) => prop !== channelKindProp)
    : regularProps;
  const bodyAdvancedProps = channelKindProp
    ? advancedProps.filter((prop) => prop !== channelKindProp)
    : advancedProps;

  const renderGroupedFields = (items: (typeof properties)[number][]) => {
    if (!items.length) {
      return null;
    }

    // Build a lookup: field name → group info
    const fieldToGroup = new Map<
      string,
      { groupKey: string; label: string; items: (typeof properties)[number][] }
    >();
    const hasGroups = Object.keys(groupDefinitions).length > 0;

    for (const [groupKey, fields] of Object.entries(groupDefinitions)) {
      const ordered = fields
        .map((field) => items.find((item) => item.name === field))
        .filter(Boolean) as (typeof properties)[number][];

      if (ordered.length === 0) continue;

      const label = domain
        ? t(`${sectionI18nPrefix}.${domain}.${groupKey}`, {
            ns: "config/groups",
            defaultValue: humanizeKey(groupKey),
          })
        : t(`groups.${groupKey}`, {
            defaultValue: humanizeKey(groupKey),
          });

      const groupInfo = { groupKey, label, items: ordered };
      for (const item of ordered) {
        fieldToGroup.set(item.name, groupInfo);
      }
    }

    const isObjectLikeField = (item: (typeof properties)[number]) => {
      const fieldSchema = (item.content.props as RjsfElementProps)?.schema;
      return fieldSchema?.type === "object";
    };

    // Walk items in order (respects fieldOrder / ui:order).
    // When we hit the first field of a group, render the whole group block.
    // Skip subsequent fields that belong to an already-rendered group.
    const renderedGroups = new Set<string>();
    const elements: React.ReactNode[] = [];

    for (const item of items) {
      const group = fieldToGroup.get(item.name);
      if (group) {
        if (renderedGroups.has(group.groupKey)) continue;
        renderedGroups.add(group.groupKey);
        elements.push(
          <div
            key={group.groupKey}
            className="space-y-4 rounded-lg border border-border/70 bg-card/30 p-4"
          >
            <div className="border-b border-border/60 pb-4 font-semibold text-primary-variant">
              {group.label}
            </div>
            <div className="space-y-6">
              {group.items.map((element) => (
                <div key={element.name}>{element.content}</div>
              ))}
            </div>
          </div>,
        );
      } else {
        elements.push(
          <div
            key={item.name}
            className={cn(hasGroups && !isObjectLikeField(item) && "px-4")}
          >
            {item.content}
          </div>,
        );
      }
    }

    return <div className="space-y-6">{elements}</div>;
  };

  // Root level renders children directly
  if (isRoot) {
    return (
      <div className="space-y-6">
        {hasCustomChildren ? (
          children
        ) : (
          <>
            {renderGroupedFields(regularProps)}
            <AddPropertyButton
              onAddProperty={onAddProperty}
              schema={schema}
              uiSchema={uiSchema}
              formData={formData}
              disabled={disabled}
              readonly={readonly}
            />

            <AdvancedCollapsible
              count={advancedProps.length}
              open={showAdvanced}
              onOpenChange={setShowAdvanced}
              isRoot
            >
              {renderGroupedFields(advancedProps)}
            </AdvancedCollapsible>
          </>
        )}
      </div>
    );
  }

  if (disableNestedCard) {
    return (
      <div className="space-y-4">
        {hasCustomChildren ? (
          children
        ) : (
          <>
            {renderGroupedFields(regularProps)}
            <AddPropertyButton
              onAddProperty={onAddProperty}
              schema={schema}
              uiSchema={uiSchema}
              formData={formData}
              disabled={disabled}
              readonly={readonly}
            />

            <AdvancedCollapsible
              count={advancedProps.length}
              open={showAdvanced}
              onOpenChange={setShowAdvanced}
            >
              {renderGroupedFields(advancedProps)}
            </AdvancedCollapsible>
          </>
        )}
      </div>
    );
  }

  // Label/description/docs header shared by the collapsible and static layouts.
  const cardHeaderTitle = (
    <CardTitle
      className={cn(
        "flex items-center text-sm",
        hasModifiedDescendants && "text-unsaved",
      )}
    >
      {inferredLabel}
      {objectRequiresRestart && <RestartRequiredIndicator className="ml-2" />}
    </CardTitle>
  );

  const cardHeaderMeta = (
    <>
      {inferredDescription && (
        <p className="mt-1 text-xs text-muted-foreground">
          {inferredDescription}
        </p>
      )}
      {fieldDocsUrl && (
        <div className="mt-1 flex items-center text-xs text-primary-variant">
          <Link
            to={fieldDocsUrl}
            target="_blank"
            rel="noopener noreferrer"
            className="inline"
            onClick={(e) => e.stopPropagation()}
          >
            {t("readTheDocumentation", { ns: "common" })}
            <LuExternalLink className="ml-2 inline-flex size-3" />
          </Link>
        </div>
      )}
    </>
  );

  const cardHeaderText = (
    <>
      {cardHeaderTitle}
      {cardHeaderMeta}
    </>
  );

  const cardHeaderContent = (
    <div className="min-w-0 pr-3">{cardHeaderText}</div>
  );

  // Body shared by the collapsible and static layouts.
  const cardBody = hasCustomChildren ? (
    children
  ) : (
    <>
      {renderGroupedFields(bodyRegularProps)}
      <AddPropertyButton
        onAddProperty={onAddProperty}
        schema={schema}
        uiSchema={uiSchema}
        formData={formData}
        disabled={disabled}
        readonly={readonly}
      />

      <AdvancedCollapsible
        count={bodyAdvancedProps.length}
        open={showAdvanced}
        onOpenChange={setShowAdvanced}
      >
        {renderGroupedFields(bodyAdvancedProps)}
      </AdvancedCollapsible>
    </>
  );

  // Static (non-collapsible) card: keep the labeled header, always show content.
  if (disableCollapsible) {
    return (
      <Card className="w-full">
        <CardHeader className="p-4">
          {channelKindContent ? (
            <div className="flex flex-col gap-1">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0 flex-1">{cardHeaderTitle}</div>
                <div className="flex shrink-0 items-center gap-2">
                  {channelKindContent}
                </div>
              </div>
              {cardHeaderMeta}
            </div>
          ) : (
            cardHeaderContent
          )}
        </CardHeader>
        <CardContent className="space-y-6 p-4 pt-0">{cardBody}</CardContent>
      </Card>
    );
  }

  // Channel instance cards show the kind select in the header, aligned with the
  // instance name, instead of as a field row inside the card body.
  if (channelKindContent) {
    return (
      <Card className="w-full">
        <Collapsible open={isOpen} onOpenChange={setIsOpen}>
          <CardHeader className="p-4">
            <div className="flex flex-col gap-1">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <CollapsibleTrigger asChild>
                  <div className="flex min-w-0 flex-1 cursor-pointer items-center">
                    {cardHeaderTitle}
                  </div>
                </CollapsibleTrigger>
                <div className="flex shrink-0 items-center gap-2">
                  {channelKindContent}
                  <CollapsibleTrigger asChild>
                    <div className="flex h-8 w-8 cursor-pointer items-center justify-center">
                      {isOpen ? (
                        <LuChevronDown className="h-4 w-4 shrink-0" />
                      ) : (
                        <LuChevronRight className="h-4 w-4 shrink-0" />
                      )}
                    </div>
                  </CollapsibleTrigger>
                </div>
              </div>
              {cardHeaderMeta}
            </div>
          </CardHeader>
          <CollapsibleContent>
            <CardContent className="space-y-6 p-4 pt-0">{cardBody}</CardContent>
          </CollapsibleContent>
        </Collapsible>
      </Card>
    );
  }

  // Nested objects render as collapsible cards
  return (
    <Card className="w-full">
      <Collapsible open={isOpen} onOpenChange={setIsOpen}>
        <CollapsibleTrigger asChild>
          <CardHeader className="cursor-pointer p-4 transition-colors hover:bg-muted/50">
            <div className="flex items-center justify-between">
              {cardHeaderContent}
              {isOpen ? (
                <LuChevronDown className="h-4 w-4 shrink-0" />
              ) : (
                <LuChevronRight className="h-4 w-4 shrink-0" />
              )}
            </div>
          </CardHeader>
        </CollapsibleTrigger>
        <CollapsibleContent>
          <CardContent className="space-y-6 p-4 pt-0">{cardBody}</CardContent>
        </CollapsibleContent>
      </Collapsible>
    </Card>
  );
}
