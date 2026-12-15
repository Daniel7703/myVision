import { baseUrl } from "@/api/baseUrl";

export function pairingLink(camera: string, code: string, base = baseUrl) {
  const normalized = base.endsWith("/") ? base : `${base}/`;
  const url = new URL("phone-camera.html", normalized);
  url.searchParams.set("camera", camera);
  url.searchParams.set("code", code);
  return url.toString();
}

export function isLoopbackHostname(hostname: string) {
  const normalized = hostname
    .trim()
    .replace(/^\[|\]$/g, "")
    .toLowerCase();
  return (
    normalized === "localhost" ||
    normalized.endsWith(".localhost") ||
    normalized === "::1" ||
    normalized === "0.0.0.0" ||
    /^127\./.test(normalized)
  );
}

export function isSecurePairingUrl(url: string) {
  try {
    return new URL(url).protocol === "https:";
  } catch {
    return false;
  }
}

export function baseUrlFromPairingUrl(url: string) {
  try {
    const parsed = new URL(url);
    const marker = "/phone-camera.html";
    const index = parsed.pathname.indexOf(marker);
    if (index < 0) {
      return null;
    }
    parsed.pathname = `${parsed.pathname.slice(0, index)}/`;
    parsed.search = "";
    parsed.hash = "";
    return parsed.toString();
  } catch {
    return null;
  }
}

export function errorMessage(error: unknown): string {
  const apiError = error as {
    response?: { data?: { message?: string; detail?: string } };
    message?: string;
  };
  return (
    apiError.response?.data?.message ||
    apiError.response?.data?.detail ||
    apiError.message ||
    ""
  );
}
