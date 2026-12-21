import axios from "axios";

import type { ChatModelConfig, ChatRuntimeConfig } from "@/types/frigateConfig";

export type ChatSkillParameterType =
  "string" | "integer" | "number" | "boolean" | "array" | "object";

export type ChatSkillParameter = {
  name: string;
  type: ChatSkillParameterType;
  required: boolean;
  description?: string;
  default?: unknown;
  choices?: unknown[] | null;
  minimum?: number | null;
  maximum?: number | null;
  min_length?: number | null;
  max_length?: number | null;
  items?: string | null;
};

export type ChatSkillRegistry = {
  source: string;
  status: string;
  status_reason?: string | null;
  version?: string | null;
  capabilities?: string[];
  platform_hints?: string[];
  dependency_hints?: string[];
  unlockable_ui_items?: string[];
};

export type ChatSkillDeployment = {
  phase?: string | null;
  result: string;
  reason: string;
  start_command?: string | null;
  deployed_files?: boolean;
};

export type ChatSkill = {
  name: string;
  description: string;
  source: string;
  kind?: string;
  registry?: ChatSkillRegistry;
  deployment?: ChatSkillDeployment;
  parameters?: ChatSkillParameter[];
};

export type ChatSkillProblem = {
  name: string;
  reason: string;
};

export type ChatSkillsResponse = {
  skills: ChatSkill[];
  problems: ChatSkillProblem[];
};

export type ChatSkillParametersResponse = {
  success: boolean;
  name: string;
  saved?: string[];
  message?: string;
};

export type ChatHarnessStatus = {
  enabled: boolean;
  reachable: boolean | null;
  model_provider: string | null;
  model_name: string | null;
  skill_count: number;
  mcp_url: string;
  last_error: string | null;
};

export type ChatHarnessProbeRequest = {
  url: string;
  model?: ChatModelConfig | null;
  runtime?: ChatRuntimeConfig | null;
};

export type ChatHarnessProbeResponse = {
  success: boolean;
  reachable: boolean;
  model: string | null;
  latency_ms: number;
  error: string | null;
};

export async function fetchChatSkills(): Promise<ChatSkillsResponse> {
  const response = await axios.get("chat/skills");
  return response.data;
}

export async function saveChatSkillParameters(
  name: string,
  values: Record<string, unknown>,
): Promise<ChatSkillParametersResponse> {
  const response = await axios.patch(
    `chat/skills/${encodeURIComponent(name)}/parameters`,
    { values },
  );
  return response.data;
}

export async function fetchChatHarnessStatus(): Promise<ChatHarnessStatus> {
  const response = await axios.get("chat/harness/status");
  return response.data;
}

export async function probeChatHarness(
  body: ChatHarnessProbeRequest,
): Promise<ChatHarnessProbeResponse> {
  const response = await axios.post("chat/harness/probe", body);
  return response.data;
}
