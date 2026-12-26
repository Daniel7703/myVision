/**
 * Types of the admin-only notification channel APIs.
 *
 * The kinds endpoint describes what every registered channel kind declares. The
 * status endpoint reports, per configured channel, whether the channel can be
 * used and what its most recent delivery did. No response of either endpoint
 * carries a credential value.
 */

export type ChannelDeliveryState = "queued" | "sent" | "retrying" | "failed";

export type ChannelDelivery = {
  delivery_id: string;
  channel: string;
  action: string;
  state: ChannelDeliveryState;
  attempts: number;
  reason: string | null;
  target: string;
  event_type: string | null;
  origin: string;
  camera: string | null;
  message_reference: string | null;
  created_at: number;
  updated_at: number;
};

export type ChannelAttachmentLimits = {
  max_size_bytes: number;
  formats: string[];
};

export type ChannelStatus = {
  name: string;
  kind: string;
  enabled: boolean;
  available: boolean;
  unavailable_reason: string | null;
  supported_actions: string[];
  attachment_limits: ChannelAttachmentLimits | null;
  reference_cache_size: number;
  reference_cache_entries: number;
  pending: number;
  queue_size: number;
  max_attempts: number;
  retry_backoff_seconds: number;
  max_backoff_seconds: number;
  last_delivery: ChannelDelivery | null;
  recent_deliveries: ChannelDelivery[];
};

export type ChannelCredentialField = {
  name: string;
  type: string;
  required: boolean;
  sensitive: boolean;
  description: string;
  default?: string | number | boolean | null;
};

export type ChannelRuntimeComponent = {
  name: string;
  description: string;
  install_method: string;
  available: boolean;
};

export type ChannelKindInfo = {
  name: string;
  description: string;
  actions: string[];
  credential_fields: ChannelCredentialField[];
  platform_requirements: {
    notes: string;
    required_components: ChannelRuntimeComponent[];
  };
  failure_semantics: {
    summary: string;
    permanent_statuses: number[];
    retries: string;
  };
  attachment_limits: ChannelAttachmentLimits;
  supports_target_override: boolean;
  delivery_defaults?: Record<string, number>;
  supports_inbound?: boolean;
};
