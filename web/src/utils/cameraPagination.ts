export const DEFAULT_CAMERA_PAGE_SIZE = 12;

export type PaginatedResult<T> = {
  items: T[];
  page: number;
  pageCount: number;
  total: number;
  startIndex: number;
  endIndex: number;
  hasPrevious: boolean;
  hasNext: boolean;
};

export function clampCameraPage(
  page: number,
  totalItems: number,
  pageSize: number,
): number {
  const size = Math.max(
    1,
    Math.floor(Number.isFinite(pageSize) ? pageSize : 1),
  );
  const pageCount = Math.max(1, Math.ceil(Math.max(0, totalItems) / size));
  if (!Number.isFinite(page)) {
    return 1;
  }
  return Math.min(pageCount, Math.max(1, Math.floor(page)));
}

export function paginateCameras<T>(
  items: T[],
  page: number,
  pageSize: number = DEFAULT_CAMERA_PAGE_SIZE,
): PaginatedResult<T> {
  const size = Math.max(
    1,
    Math.floor(Number.isFinite(pageSize) ? pageSize : 1),
  );
  const total = items.length;
  const pageCount = Math.max(1, Math.ceil(total / size));
  const current = clampCameraPage(page, total, size);
  const startIndex = (current - 1) * size;
  const endIndex = Math.min(total, startIndex + size);
  return {
    items: items.slice(startIndex, endIndex),
    page: current,
    pageCount,
    total,
    startIndex,
    endIndex,
    hasPrevious: current > 1,
    hasNext: current < pageCount,
  };
}
