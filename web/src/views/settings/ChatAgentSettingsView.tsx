import { useCallback, useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import type { TFunction } from "i18next";
import useSWR, { useSWRConfig } from "swr";
import axios from "axios";
import { toast } from "sonner";
import { LuCheck, LuRefreshCw, LuTriangleAlert, LuX } from "react-icons/lu";

import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectGroup,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Switch } from "@/components/ui/switch";
import { Textarea } from "@/components/ui/textarea";
import {
  fetchChatHarnessStatus,
  fetchChatSkills,
  probeChatHarness,
  saveChatSkillParameters,
  type ChatHarnessProbeResponse,
  type ChatHarnessStatus,
  type ChatSkill,
  type ChatSkillParameter,
  type ChatSkillsResponse,
} from "@/api/chatSettings";
import { cn } from "@/lib/utils";
import type { ChatConfig, FrigateConfig } from "@/types/frigateConfig";

type ChatFormState = {
  enabled: boolean;
  url: string;
  mcpHost: string;
  mcpPort: number;
  mcpUrl: string;
  skillsAll: boolean;
  selectedSkills: string[];
};

function formFromChat(chat: ChatConfig): ChatFormState {
  const harness = chat.harness;

  return {
    enabled: harness.enabled,
    url: harness.url,
    mcpHost: harness.mcp_host,
    mcpPort: harness.mcp_port,
    mcpUrl: harness.mcp_url,
    skillsAll: chat.skills.enabled.length === 0,
    selectedSkills: [...chat.skills.enabled],
  };
}

function errorDetail(error: unknown): string {
  return (
    (
      error as {
        response?: { data?: { message?: string; detail?: string } };
        message?: string;
      }
    )?.response?.data?.message ||
    (
      error as {
        response?: { data?: { message?: string; detail?: string } };
      }
    )?.response?.data?.detail ||
    (error as Error).message ||
    ""
  );
}

function urlIsValid(value: string): boolean {
  if (!value.trim()) {
    return false;
  }

  try {
    const parsed = new URL(value);
    return parsed.protocol === "http:" || parsed.protocol === "https:";
  } catch {
    return false;
  }
}

export default function ChatAgentSettingsView() {
  const { t } = useTranslation(["views/settings", "common"]);
  const { mutate: globalMutate } = useSWRConfig();
  const { data: config, mutate: mutateConfig } =
    useSWR<FrigateConfig>("config");
  const {
    data: status,
    error: statusError,
    isLoading: statusLoading,
    mutate: mutateStatus,
  } = useSWR<ChatHarnessStatus>("chat/harness/status", fetchChatHarnessStatus, {
    refreshInterval: 30000,
  });
  const {
    data: skills,
    error: skillsError,
    isLoading: skillsLoading,
    mutate: mutateSkills,
  } = useSWR<ChatSkillsResponse>("chat/skills", fetchChatSkills);

  const [form, setForm] = useState<ChatFormState | null>(null);
  const [saving, setSaving] = useState(false);
  const [testing, setTesting] = useState(false);
  const [formError, setFormError] = useState<string | null>(null);
  const [fieldErrors, setFieldErrors] = useState<Record<string, string>>({});
  const [probe, setProbe] = useState<ChatHarnessProbeResponse | null>(null);
  const [restartMessage, setRestartMessage] = useState<string | null>(null);

  const chat = config?.chat;

  useEffect(() => {
    if (!chat) {
      return;
    }

    setForm(formFromChat(chat));
  }, [chat]);

  const update = useCallback(
    <K extends keyof ChatFormState>(key: K, value: ChatFormState[K]) => {
      setForm((current) => (current ? { ...current, [key]: value } : current));
      setFieldErrors((current) => {
        if (!current[key]) {
          return current;
        }
        const next = { ...current };
        delete next[key];
        return next;
      });
    },
    [],
  );

  const validSkills = useMemo(() => skills?.skills ?? [], [skills]);
  const problems = skills?.problems ?? [];

  const missingEnabled = useMemo(() => {
    if (!form || form.skillsAll) {
      return [];
    }

    const known = new Set(validSkills.map((skill) => skill.name));
    return form.selectedSkills.filter((name) => !known.has(name));
  }, [form, validSkills]);

  const validate = useCallback((): boolean => {
    if (!form) return false;

    const errors: Record<string, string> = {};

    if (form.enabled && !urlIsValid(form.url)) {
      errors.url = t("chatAgent.errors.url");
    }

    if (form.mcpUrl.trim() && !urlIsValid(form.mcpUrl)) {
      errors.mcpUrl = t("chatAgent.errors.mcpUrl");
    }

    if (form.mcpPort < 1 || form.mcpPort > 65535) {
      errors.mcpPort = t("chatAgent.errors.mcpPort");
    }

    if (!form.skillsAll && form.selectedSkills.length === 0) {
      errors.skills = t("chatAgent.errors.skills");
    }

    setFieldErrors(errors);
    return Object.keys(errors).length === 0;
  }, [form, t]);

  const save = useCallback(async () => {
    if (!form || saving || !validate()) {
      return;
    }

    setSaving(true);
    setFormError(null);
    setRestartMessage(null);

    try {
      const response = await axios.put("config/set", {
        requires_restart: 0,
        config_data: {
          chat: {
            harness: {
              enabled: form.enabled,
              url: form.url.trim(),
              mcp_host: form.mcpHost.trim(),
              mcp_port: form.mcpPort,
              mcp_url: form.mcpUrl.trim(),
            },
            skills: {
              enabled: form.skillsAll ? [] : form.selectedSkills,
            },
          },
        },
      });

      if (response.data?.restart_required) {
        setRestartMessage(
          response.data.restart_message || t("chatAgent.restartHint"),
        );
      }

      await Promise.all([
        mutateConfig(),
        mutateStatus(),
        mutateSkills(),
        globalMutate("config"),
      ]);

      toast.success(t("toast.save.success", { ns: "common" }), {
        position: "top-center",
      });
    } catch (error) {
      setFormError(errorDetail(error) || t("chatAgent.errors.saveFailed"));
    } finally {
      setSaving(false);
    }
  }, [
    form,
    globalMutate,
    mutateConfig,
    mutateSkills,
    mutateStatus,
    saving,
    t,
    validate,
  ]);

  const testConnection = useCallback(async () => {
    if (!form || testing) return;

    if (!urlIsValid(form.url)) {
      setFieldErrors((current) => ({
        ...current,
        url: t("chatAgent.errors.url"),
      }));
      return;
    }

    setTesting(true);
    setProbe(null);

    try {
      const result = await probeChatHarness({
        url: form.url.trim(),
        model: null,
        runtime: null,
      });
      setProbe(result);
    } catch (error) {
      setProbe({
        success: false,
        reachable: false,
        model: null,
        latency_ms: 0,
        error: errorDetail(error) || t("chatAgent.errors.probeFailed"),
      });
    } finally {
      setTesting(false);
    }
  }, [form, t, testing]);

  const toggleSkill = useCallback(
    (name: string, checked: boolean, allNames: string[]) => {
      setForm((current) => {
        if (!current) return current;
        // When "all" is enabled the individual boxes are checked but the
        // explicit selection is empty. Start from every installed skill so
        // unchecking one skill keeps the rest selected instead of clearing all.
        const selected = new Set(
          current.skillsAll ? allNames : current.selectedSkills,
        );

        if (checked) {
          selected.add(name);
        } else {
          selected.delete(name);
        }

        return {
          ...current,
          skillsAll: false,
          selectedSkills: [...selected],
        };
      });
      setFieldErrors((current) => {
        if (!current.skills) return current;
        const next = { ...current };
        delete next.skills;
        return next;
      });
    },
    [],
  );

  if (!form) {
    return (
      <div className="flex items-center gap-2 text-sm text-muted-foreground">
        <ActivityIndicator className="size-4" />
        {t("chatAgent.loading")}
      </div>
    );
  }

  return (
    <div
      className="w-full max-w-5xl space-y-6"
      data-testid="chat-agent-settings"
    >
      <div>
        <h2 className="text-lg font-medium">{t("chatAgent.title")}</h2>
        <p className="text-sm text-muted-foreground">
          {t("chatAgent.description")}
        </p>
      </div>

      <section className="space-y-3 rounded-lg border border-border p-4">
        <div className="flex items-center justify-between gap-2">
          <h3 className="font-medium">{t("chatAgent.status.title")}</h3>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-7"
            onClick={() => mutateStatus()}
            disabled={statusLoading}
            aria-label={t("chatAgent.status.refresh")}
          >
            <LuRefreshCw className="size-3.5" />
          </Button>
        </div>

        {statusError ? (
          <div className="flex items-start gap-2 text-sm text-danger">
            <LuTriangleAlert className="mt-0.5 size-4 shrink-0" />
            {t("chatAgent.status.loadError")}
          </div>
        ) : statusLoading && !status ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <ActivityIndicator className="size-4" />
            {t("chatAgent.status.loading")}
          </div>
        ) : (
          <div className="grid gap-2 text-sm sm:grid-cols-2">
            <StatusRow label={t("chatAgent.status.enabled")}>
              <Badge variant={status?.enabled ? "default" : "secondary"}>
                {status?.enabled
                  ? t("chatAgent.status.on")
                  : t("chatAgent.status.off")}
              </Badge>
            </StatusRow>
            <StatusRow label={t("chatAgent.status.reachable")}>
              {status?.reachable === null ? (
                t("chatAgent.status.unknown")
              ) : (
                <Badge variant={status?.reachable ? "default" : "destructive"}>
                  {status?.reachable
                    ? t("chatAgent.status.online")
                    : t("chatAgent.status.offline")}
                </Badge>
              )}
            </StatusRow>
            <StatusRow label={t("chatAgent.status.modelProvider")}>
              {status?.model_provider || t("chatAgent.status.unknown")}
            </StatusRow>
            <StatusRow label={t("chatAgent.status.modelName")}>
              {status?.model_name || t("chatAgent.status.unknown")}
            </StatusRow>
            <StatusRow label={t("chatAgent.status.skillCount")}>
              {status?.skill_count ?? 0}
            </StatusRow>
            <StatusRow label={t("chatAgent.status.mcpUrl")}>
              <span className="break-all">{status?.mcp_url || "—"}</span>
            </StatusRow>
            {status?.last_error && (
              <div className="flex items-start gap-2 text-sm text-danger sm:col-span-2">
                <LuTriangleAlert className="mt-0.5 size-4 shrink-0" />
                <span className="break-words">{status.last_error}</span>
              </div>
            )}
          </div>
        )}

        {!status?.model_provider && (
          <div className="rounded-md bg-secondary p-3 text-sm text-muted-foreground">
            {t("chatAgent.status.noModel")}
          </div>
        )}

        {!form.enabled && (
          <div className="rounded-md bg-secondary p-3 text-sm text-muted-foreground">
            {t("chatAgent.status.builtInHint")}
          </div>
        )}
      </section>

      <section className="space-y-4 rounded-lg border border-border p-4">
        <div>
          <h3 className="font-medium">{t("chatAgent.connection.title")}</h3>
          <p className="text-sm text-muted-foreground">
            {t("chatAgent.connection.description")}
          </p>
        </div>

        <div className="flex items-center justify-between gap-3">
          <div>
            <Label htmlFor="chat-enabled">
              {t("chatAgent.connection.enabled")}
            </Label>
            <p className="text-xs text-muted-foreground">
              {t("chatAgent.connection.enabledHelp")}
            </p>
          </div>
          <Switch
            id="chat-enabled"
            checked={form.enabled}
            onCheckedChange={(checked) => update("enabled", checked)}
          />
        </div>

        <Field
          label={t("chatAgent.connection.url")}
          error={fieldErrors.url}
          help={t("chatAgent.connection.urlHelp")}
        >
          <Input
            value={form.url}
            onChange={(event) => update("url", event.target.value)}
            placeholder="http://chat-agent:8000"
          />
        </Field>

        <Field
          label={t("chatAgent.connection.mcpUrl")}
          error={fieldErrors.mcpUrl}
          help={t("chatAgent.connection.mcpUrlHelp")}
        >
          <Input
            value={form.mcpUrl}
            onChange={(event) => update("mcpUrl", event.target.value)}
            placeholder="http://127.0.0.1:5002/mcp"
          />
        </Field>

        <div className="grid gap-3 sm:grid-cols-2">
          <Field
            label={t("chatAgent.connection.mcpHost")}
            help={t("chatAgent.connection.mcpHostHelp")}
          >
            <Input
              value={form.mcpHost}
              onChange={(event) => update("mcpHost", event.target.value)}
            />
          </Field>
          <Field
            label={t("chatAgent.connection.mcpPort")}
            error={fieldErrors.mcpPort}
          >
            <Input
              type="number"
              min={1}
              max={65535}
              value={form.mcpPort}
              onChange={(event) =>
                update("mcpPort", Number(event.target.value))
              }
            />
          </Field>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="outline"
            onClick={testConnection}
            disabled={testing}
          >
            {testing && <ActivityIndicator className="mr-2 size-4" />}
            {t("chatAgent.connection.test")}
          </Button>
          {probe && (
            <div
              className={cn(
                "flex items-start gap-2 text-sm",
                probe.success ? "text-success" : "text-danger",
              )}
              role="status"
            >
              {probe.success ? (
                <LuCheck className="mt-0.5 size-4 shrink-0" />
              ) : (
                <LuX className="mt-0.5 size-4 shrink-0" />
              )}
              <span>
                {probe.success
                  ? t("chatAgent.connection.testSuccess", {
                      model: probe.model || t("chatAgent.status.unknown"),
                      latency: Math.round(probe.latency_ms),
                    })
                  : probe.error || t("chatAgent.errors.probeFailed")}
              </span>
            </div>
          )}
        </div>
      </section>

      <section className="space-y-4 rounded-lg border border-border p-4">
        <div className="flex items-center justify-between gap-2">
          <div>
            <h3 className="font-medium">{t("chatAgent.skills.title")}</h3>
            <p className="text-sm text-muted-foreground">
              {t("chatAgent.skills.description")}
            </p>
          </div>
          <Button
            type="button"
            variant="ghost"
            size="icon"
            className="size-7"
            onClick={() => mutateSkills()}
            disabled={skillsLoading}
            aria-label={t("chatAgent.skills.refresh")}
          >
            <LuRefreshCw className="size-3.5" />
          </Button>
        </div>

        <label className="flex items-center gap-2 text-sm">
          <Checkbox
            checked={form.skillsAll}
            onCheckedChange={(checked) => {
              update("skillsAll", checked === true);
              if (checked === true) {
                update("selectedSkills", []);
              }
            }}
          />
          {t("chatAgent.skills.all")}
        </label>

        {skillsError ? (
          <div className="text-sm text-danger">
            {t("chatAgent.skills.loadError")}
          </div>
        ) : skillsLoading && !skills ? (
          <div className="flex items-center gap-2 text-sm text-muted-foreground">
            <ActivityIndicator className="size-4" />
            {t("chatAgent.skills.loading")}
          </div>
        ) : (
          <div className="space-y-2">
            {validSkills.length === 0 && (
              <p className="text-sm text-muted-foreground">
                {t("chatAgent.skills.empty")}
              </p>
            )}
            {validSkills.map((skill) => {
              const checked =
                form.skillsAll || form.selectedSkills.includes(skill.name);
              const parameters = skill.parameters ?? [];

              return (
                <div
                  key={skill.name}
                  className="rounded-md border border-border p-2 text-sm"
                >
                  <label className="flex items-start gap-2">
                    <Checkbox
                      checked={checked}
                      onCheckedChange={(value) =>
                        toggleSkill(
                          skill.name,
                          value === true,
                          validSkills.map((item) => item.name),
                        )
                      }
                    />
                    <span className="min-w-0">
                      <span className="flex flex-wrap items-center gap-1.5">
                        <span className="font-medium">{skill.name}</span>
                        <Badge variant="outline">
                          {t(`chatAgent.skills.source.${skill.source}`, {
                            defaultValue: skill.source,
                          })}
                        </Badge>
                      </span>
                      <span className="block text-xs text-muted-foreground">
                        {skill.description}
                      </span>
                    </span>
                  </label>

                  <div className="mt-2 space-y-3 pl-6">
                    <SkillRegistry skill={skill} />
                    <SkillDeployment skill={skill} />
                    {parameters.length > 0 && (
                      <SkillParameters skill={skill} parameters={parameters} />
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {problems.length > 0 && (
          <div className="space-y-1 rounded-md bg-secondary p-3 text-sm">
            <div className="font-medium">{t("chatAgent.skills.problems")}</div>
            {problems.map((problem) => (
              <div key={problem.name} className="text-xs text-danger">
                {problem.name}: {problem.reason}
              </div>
            ))}
          </div>
        )}

        {missingEnabled.length > 0 && (
          <div className="text-xs text-danger">
            {t("chatAgent.skills.missing", {
              skills: missingEnabled.join(", "),
            })}
          </div>
        )}
        {fieldErrors.skills && (
          <div className="text-xs text-danger">{fieldErrors.skills}</div>
        )}
      </section>

      {formError && (
        <div className="flex items-start gap-2 rounded-md border border-danger/40 bg-danger/10 p-3 text-sm text-danger">
          <LuTriangleAlert className="mt-0.5 size-4 shrink-0" />
          {formError}
        </div>
      )}
      {restartMessage && (
        <div className="flex items-start gap-2 rounded-md border border-selected/40 bg-selected/10 p-3 text-sm">
          <LuTriangleAlert className="mt-0.5 size-4 shrink-0 text-selected" />
          {restartMessage}
        </div>
      )}

      <div className="flex justify-end gap-2">
        <Button
          type="button"
          variant="outline"
          onClick={() => {
            setForm(chat ? formFromChat(chat) : null);
            setFormError(null);
            setFieldErrors({});
            setProbe(null);
            setRestartMessage(null);
            mutateConfig();
          }}
          disabled={saving}
        >
          {t("button.cancel", { ns: "common" })}
        </Button>
        <Button type="button" variant="select" onClick={save} disabled={saving}>
          {saving && <ActivityIndicator className="mr-2 size-4" />}
          {t("button.save", { ns: "common" })}
        </Button>
      </div>
    </div>
  );
}

function StatusRow({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex items-center justify-between gap-2">
      <span className="text-muted-foreground">{label}</span>
      <span>{children}</span>
    </div>
  );
}

function Field({
  label,
  help,
  error,
  children,
}: {
  label: string;
  help?: string;
  error?: string;
  children: React.ReactNode;
}) {
  return (
    <div className="space-y-1">
      <Label>{label}</Label>
      {children}
      {help && !error && (
        <p className="text-xs text-muted-foreground">{help}</p>
      )}
      {error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

// The draft of one skill: the text of a field, or the state of a switch. A
// parameter that was never touched keeps the value that is already saved.
type ParameterDraft = Record<string, string | boolean>;

// The draft value of a choice field that leaves the parameter untouched.
const NO_CHOICE = "none";

function formatValue(value: unknown): string {
  const text = JSON.stringify(value);
  return text === undefined ? String(value) : text;
}

function parameterTypeLabel(t: TFunction, type: string): string {
  switch (type) {
    case "integer":
      return t("chatAgent.skills.parameters.type.integer");
    case "number":
      return t("chatAgent.skills.parameters.type.number");
    case "boolean":
      return t("chatAgent.skills.parameters.type.boolean");
    case "array":
      return t("chatAgent.skills.parameters.type.array");
    case "object":
      return t("chatAgent.skills.parameters.type.object");
    default:
      return t("chatAgent.skills.parameters.type.string");
  }
}

function parameterConstraints(
  parameter: ChatSkillParameter,
  t: TFunction,
): string[] {
  const lines: string[] = [];
  const unbounded = t("chatAgent.skills.parameters.unbounded");

  if (parameter.default !== undefined && parameter.default !== null) {
    lines.push(
      t("chatAgent.skills.parameters.default", {
        value: formatValue(parameter.default),
      }),
    );
  }

  if (parameter.choices && parameter.choices.length > 0) {
    lines.push(
      t("chatAgent.skills.parameters.choices", {
        values: parameter.choices.map(formatValue).join(", "),
      }),
    );
  }

  if (parameter.minimum != null || parameter.maximum != null) {
    lines.push(
      t("chatAgent.skills.parameters.range", {
        minimum: parameter.minimum ?? unbounded,
        maximum: parameter.maximum ?? unbounded,
      }),
    );
  }

  if (parameter.min_length != null || parameter.max_length != null) {
    lines.push(
      t("chatAgent.skills.parameters.length", {
        minimum: parameter.min_length ?? unbounded,
        maximum: parameter.max_length ?? unbounded,
      }),
    );
  }

  if (parameter.items) {
    lines.push(
      t("chatAgent.skills.parameters.items", { type: parameter.items }),
    );
  }

  return lines;
}

function buildValues(
  parameters: ChatSkillParameter[],
  draft: ParameterDraft,
  t: TFunction,
): { values: Record<string, unknown>; errors: Record<string, string> } {
  const values: Record<string, unknown> = {};
  const errors: Record<string, string> = {};

  for (const parameter of parameters) {
    const raw = draft[parameter.name];
    const choices = parameter.choices ?? [];

    if (choices.length > 0) {
      if (typeof raw !== "string" || raw === NO_CHOICE) {
        continue;
      }

      const choice = choices[Number(raw)];

      if (choice === undefined) {
        errors[parameter.name] = t("chatAgent.skills.parameters.errors.choice");
        continue;
      }

      values[parameter.name] = choice;
      continue;
    }

    if (parameter.type === "boolean") {
      if (typeof raw === "boolean") {
        values[parameter.name] = raw;
      }
      continue;
    }

    const text = typeof raw === "string" ? raw : "";

    if (parameter.type === "string") {
      // An empty field leaves the saved value alone, so a saved empty string
      // cannot be replaced by accident.
      if (text !== "") {
        values[parameter.name] = text;
      }
      continue;
    }

    if (text.trim() === "") {
      continue;
    }

    if (parameter.type === "integer" || parameter.type === "number") {
      const parsed = Number(text);

      if (
        !Number.isFinite(parsed) ||
        (parameter.type === "integer" && !Number.isInteger(parsed))
      ) {
        errors[parameter.name] =
          parameter.type === "integer"
            ? t("chatAgent.skills.parameters.errors.integer")
            : t("chatAgent.skills.parameters.errors.number");
        continue;
      }

      values[parameter.name] = parsed;
      continue;
    }

    let parsed: unknown;

    try {
      parsed = JSON.parse(text);
    } catch {
      errors[parameter.name] = t("chatAgent.skills.parameters.errors.json");
      continue;
    }

    if (parameter.type === "array" && !Array.isArray(parsed)) {
      errors[parameter.name] = t("chatAgent.skills.parameters.errors.array");
      continue;
    }

    if (
      parameter.type === "object" &&
      (parsed === null || typeof parsed !== "object" || Array.isArray(parsed))
    ) {
      errors[parameter.name] = t("chatAgent.skills.parameters.errors.object");
      continue;
    }

    values[parameter.name] = parsed;
  }

  return { values, errors };
}

function ParameterField({
  parameter,
  value,
  error,
  onChange,
}: {
  parameter: ChatSkillParameter;
  value: string | boolean | undefined;
  error?: string;
  onChange: (value: string | boolean) => void;
}) {
  const { t } = useTranslation(["views/settings"]);
  const id = useId();
  const choices = parameter.choices ?? [];
  const constraints = parameterConstraints(parameter, t);

  return (
    <div className="space-y-1">
      <Label htmlFor={id} className="flex flex-wrap items-center gap-1.5">
        <span className="font-medium">{parameter.name}</span>
        <Badge variant="outline">{parameterTypeLabel(t, parameter.type)}</Badge>
        <Badge variant={parameter.required ? "default" : "secondary"}>
          {parameter.required
            ? t("chatAgent.skills.parameters.required")
            : t("chatAgent.skills.parameters.optional")}
        </Badge>
      </Label>

      {choices.length > 0 ? (
        <Select
          value={typeof value === "string" ? value : NO_CHOICE}
          onValueChange={(next) => onChange(next)}
        >
          <SelectTrigger id={id} className="h-9">
            <SelectValue
              placeholder={t("chatAgent.skills.parameters.noValue")}
            />
          </SelectTrigger>
          <SelectContent>
            <SelectGroup>
              <SelectItem value={NO_CHOICE}>
                {t("chatAgent.skills.parameters.noValue")}
              </SelectItem>
              {choices.map((choice, index) => (
                <SelectItem key={index} value={String(index)}>
                  {formatValue(choice)}
                </SelectItem>
              ))}
            </SelectGroup>
          </SelectContent>
        </Select>
      ) : parameter.type === "boolean" ? (
        <Switch
          id={id}
          checked={
            typeof value === "boolean" ? value : parameter.default === true
          }
          onCheckedChange={(checked) => onChange(checked)}
        />
      ) : parameter.type === "integer" || parameter.type === "number" ? (
        <Input
          id={id}
          type="number"
          step={parameter.type === "integer" ? 1 : "any"}
          min={parameter.minimum ?? undefined}
          max={parameter.maximum ?? undefined}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => onChange(event.target.value)}
        />
      ) : parameter.type === "array" || parameter.type === "object" ? (
        <Textarea
          id={id}
          rows={3}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => onChange(event.target.value)}
          placeholder={
            parameter.type === "array"
              ? t("chatAgent.skills.parameters.arrayPlaceholder")
              : t("chatAgent.skills.parameters.objectPlaceholder")
          }
        />
      ) : (
        <Input
          id={id}
          value={typeof value === "string" ? value : ""}
          onChange={(event) => onChange(event.target.value)}
        />
      )}

      {parameter.description && (
        <p className="text-xs text-muted-foreground">{parameter.description}</p>
      )}
      {constraints.map((line, index) => (
        <p
          key={`${parameter.name}-${index}`}
          className="text-xs text-muted-foreground"
        >
          {line}
        </p>
      ))}
      {error && <p className="text-xs text-danger">{error}</p>}
    </div>
  );
}

function SkillParameters({
  skill,
  parameters,
}: {
  skill: ChatSkill;
  parameters: ChatSkillParameter[];
}) {
  const { t } = useTranslation(["views/settings"]);
  const [draft, setDraft] = useState<ParameterDraft>({});
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const change = useCallback((name: string, value: string | boolean) => {
    setDraft((current) => ({ ...current, [name]: value }));
    setErrors((current) => {
      if (!current[name]) {
        return current;
      }
      const next = { ...current };
      delete next[name];
      return next;
    });
    setSaved(false);
  }, []);

  const submit = useCallback(
    async (values: Record<string, unknown>) => {
      setSaving(true);
      setFailure(null);
      setSaved(false);

      try {
        await saveChatSkillParameters(skill.name, values);
        setDraft({});
        setSaved(true);
        toast.success(t("chatAgent.skills.parameters.saved"), {
          position: "top-center",
        });
      } catch (error) {
        setFailure(
          errorDetail(error) ||
            t("chatAgent.skills.parameters.errors.saveFailed"),
        );
      } finally {
        setSaving(false);
      }
    },
    [skill.name, t],
  );

  const save = useCallback(() => {
    const built = buildValues(parameters, draft, t);
    setErrors(built.errors);

    if (Object.keys(built.errors).length > 0) {
      return;
    }

    void submit(built.values);
  }, [draft, parameters, submit, t]);

  const clear = useCallback(() => {
    const values: Record<string, unknown> = {};

    for (const parameter of parameters) {
      values[parameter.name] = null;
    }

    void submit(values);
  }, [parameters, submit]);

  return (
    <div className="space-y-3 border-t border-border pt-2">
      <div>
        <div className="text-xs font-medium">
          {t("chatAgent.skills.parameters.title")}
        </div>
        <p className="text-xs text-muted-foreground">
          {t("chatAgent.skills.parameters.hint")}
        </p>
      </div>

      {parameters.map((parameter) => (
        <ParameterField
          key={parameter.name}
          parameter={parameter}
          value={draft[parameter.name]}
          error={errors[parameter.name]}
          onChange={(value) => change(parameter.name, value)}
        />
      ))}

      <div className="flex flex-wrap items-center gap-2">
        <Button
          type="button"
          variant="outline"
          size="sm"
          onClick={save}
          disabled={saving}
        >
          {saving && <ActivityIndicator className="mr-2 size-4" />}
          {t("chatAgent.skills.parameters.save")}
        </Button>
        <Button
          type="button"
          variant="ghost"
          size="sm"
          onClick={clear}
          disabled={saving}
        >
          {t("chatAgent.skills.parameters.clear")}
        </Button>
        {saved && (
          <span className="text-xs text-success">
            {t("chatAgent.skills.parameters.saved")}
          </span>
        )}
      </div>

      {failure && (
        <p className="text-xs text-danger" role="alert">
          {failure}
        </p>
      )}
    </div>
  );
}

function RegistryRow({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <div className="flex flex-wrap items-baseline gap-2">
      <span className="text-muted-foreground">{label}</span>
      <span className="flex flex-wrap items-center gap-1.5">{children}</span>
    </div>
  );
}

function SkillRegistry({ skill }: { skill: ChatSkill }) {
  const { t } = useTranslation(["views/settings"]);
  const registry = skill.registry;

  if (!registry) {
    return null;
  }

  const capabilities = registry.capabilities ?? [];
  const platform = registry.platform_hints ?? [];
  const dependencies = registry.dependency_hints ?? [];
  const uiItems = registry.unlockable_ui_items ?? [];
  const none = t("chatAgent.skills.registry.none");

  return (
    <div className="space-y-1 border-t border-border pt-2 text-xs">
      <div className="font-medium">{t("chatAgent.skills.registry.title")}</div>
      <RegistryRow label={t("chatAgent.skills.registry.status")}>
        <Badge variant={registry.status === "valid" ? "default" : "secondary"}>
          {registry.status === "valid"
            ? t("chatAgent.skills.registry.valid")
            : t("chatAgent.skills.registry.unavailable")}
        </Badge>
        {registry.status_reason && (
          <span className="text-danger">{registry.status_reason}</span>
        )}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.registry.version")}>
        {registry.version || none}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.registry.capabilities")}>
        {capabilities.length > 0 ? capabilities.join(", ") : none}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.registry.platform")}>
        {platform.length > 0 ? platform.join(", ") : none}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.registry.dependencies")}>
        {dependencies.length > 0 ? dependencies.join(", ") : none}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.registry.uiItems")}>
        {uiItems.length > 0 ? uiItems.join(", ") : none}
      </RegistryRow>
      <p className="text-muted-foreground">
        {t("chatAgent.skills.registry.readOnly")}
      </p>
    </div>
  );
}

function SkillDeployment({ skill }: { skill: ChatSkill }) {
  const { t } = useTranslation(["views/settings"]);
  const deployment = skill.deployment;

  if (!deployment) {
    return null;
  }

  const none = t("chatAgent.skills.registry.none");
  const succeeded = deployment.result === "success";
  const phase = deployment.phase ?? null;
  const startCommand = succeeded ? (deployment.start_command ?? null) : null;

  return (
    <div className="space-y-1 border-t border-border pt-2 text-xs">
      <div className="font-medium">
        {t("chatAgent.skills.deployment.title")}
      </div>
      <RegistryRow label={t("chatAgent.skills.deployment.status")}>
        <Badge variant={succeeded ? "default" : "secondary"}>
          {deploymentResultLabel(t, deployment.result)}
        </Badge>
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.deployment.phase")}>
        {phase ? deploymentPhaseLabel(t, phase) : none}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.deployment.reason")}>
        {deployment.reason}
      </RegistryRow>
      <RegistryRow label={t("chatAgent.skills.deployment.startCommand")}>
        {startCommand ? (
          <code className="rounded bg-secondary px-1 py-0.5">
            {startCommand}
          </code>
        ) : (
          none
        )}
      </RegistryRow>
      <p className="text-muted-foreground">
        {t("chatAgent.skills.deployment.readOnly")}
      </p>
      {deployment.deployed_files && (
        <p className="text-muted-foreground">
          {t("chatAgent.skills.deployment.deleteHint")}
        </p>
      )}
    </div>
  );
}

function deploymentResultLabel(t: TFunction, result: string): string {
  switch (result) {
    case "success":
      return t("chatAgent.skills.deployment.success");
    case "failure":
      return t("chatAgent.skills.deployment.failure");
    case "cancelled":
      return t("chatAgent.skills.deployment.cancelled");
    case "not_deployed":
      return t("chatAgent.skills.deployment.notDeployed");
    default:
      return result;
  }
}

function deploymentPhaseLabel(t: TFunction, phase: string): string {
  switch (phase) {
    case "plan":
      return t("chatAgent.skills.deployment.phases.plan");
    case "probe":
      return t("chatAgent.skills.deployment.phases.probe");
    case "install":
      return t("chatAgent.skills.deployment.phases.install");
    case "smoke":
      return t("chatAgent.skills.deployment.phases.smoke");
    case "register":
      return t("chatAgent.skills.deployment.phases.register");
    case "rollback":
      return t("chatAgent.skills.deployment.phases.rollback");
    default:
      return phase;
  }
}
