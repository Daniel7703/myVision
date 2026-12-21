import axios from "axios";

import type {
  BrandAccount,
  BrandAccountUpdateRequest,
  BrandAccountUpdateResponse,
  BrandAccountsResponse,
  BrandCameraCreateRequest,
  BrandCameraCreateResponse,
  BrandDiscoveryResponse,
  BrandProvider,
  BrandProvidersResponse,
} from "@/types/cameraWizard";

export async function fetchBrandProviders(): Promise<BrandProvider[]> {
  const response = await axios.get<BrandProvidersResponse>(
    "brand_cameras/providers",
  );
  return response.data.providers;
}

export async function fetchBrandAccounts(): Promise<BrandAccount[]> {
  const response = await axios.get<BrandAccountsResponse>(
    "brand_cameras/accounts",
  );
  return response.data.accounts;
}

export async function saveBrandAccount(
  accountId: string,
  body: BrandAccountUpdateRequest,
): Promise<BrandAccountUpdateResponse> {
  const response = await axios.put<BrandAccountUpdateResponse>(
    `brand_cameras/accounts/${encodeURIComponent(accountId)}`,
    body,
  );
  return response.data;
}

export async function discoverBrandDevices(
  accountId: string,
): Promise<BrandDiscoveryResponse> {
  const response = await axios.post<BrandDiscoveryResponse>(
    `brand_cameras/accounts/${encodeURIComponent(accountId)}/discover`,
  );
  return response.data;
}

export async function createBrandCamera(
  body: BrandCameraCreateRequest,
): Promise<BrandCameraCreateResponse> {
  const response = await axios.post<BrandCameraCreateResponse>(
    "brand_cameras/cameras",
    body,
  );
  return response.data;
}
