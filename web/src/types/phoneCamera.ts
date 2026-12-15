export type PhoneCameraSummary = {
  camera: string;
  version: number;
  configured: boolean;
  online: boolean;
  paired: boolean;
  pairing_active: boolean;
  pairing_expires_at: number | null;
  last_publish_at: number | null;
  never_published: boolean;
};

export type PhoneCameraList = {
  cameras: PhoneCameraSummary[];
};

export type PhoneCameraPairingUrlOption = {
  url: string;
  source: "public_url" | "request" | "interface" | string;
  interface: string | null;
  secure: boolean;
  usable: boolean;
};

export type PhoneCameraPairingUrlStatus = "ready" | "insecure" | "unavailable";

export type PhoneCameraPairingResponse = {
  success: boolean;
  camera: PhoneCameraSummary;
  pairing_code: string;
  pairing_expires_at: number;
  pairing_url?: string | null;
  pairing_url_status?: PhoneCameraPairingUrlStatus;
  pairing_url_options?: PhoneCameraPairingUrlOption[];
};

export type PhoneCameraCreateResponse = PhoneCameraPairingResponse;
