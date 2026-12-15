import { useEffect, useRef, useState } from "react";
import axios from "axios";
import { useTranslation } from "react-i18next";
import { FaCheck, FaDownload, FaTrash } from "react-icons/fa6";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { PlatformAwareSheet } from "@/components/overlay/dialog/PlatformAwareDialog";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button, buttonVariants } from "@/components/ui/button";
import { applyCameraTuningPatch, chatArtifactContentUrl } from "@/api/chat";
import { useIsAdmin } from "@/hooks/use-is-admin";
import type {
  ChatArtifact,
  ChatArtifactConfigPatchPreview,
  ChatArtifactPreview,
  ChatArtifactPreviewBlock,
  ChatArtifactPreviewSheet,
} from "@/types/artifact";
import { getUnitSizeFromBytes } from "@/utils/storageUtil";
import { cn } from "@/lib/utils";

type ChatArtifactPanelProps = {
  artifact: ChatArtifact | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDelete?: (artifact: ChatArtifact) => Promise<void>;
  onArtifactUpdated?: (artifact: ChatArtifact) => void;
};

function TextPreview({
  text,
  truncated,
}: {
  text: string;
  truncated?: boolean;
}) {
  const { t } = useTranslation(["views/chat"]);

  return (
    <div className="flex flex-col gap-2">
      <pre className="max-h-[70vh] overflow-auto whitespace-pre-wrap break-words rounded-md border bg-muted/40 p-3 font-mono text-xs">
        {text}
      </pre>
      {truncated && (
        <p className="text-xs text-muted-foreground">
          {t("artifact.preview_truncated")}
        </p>
      )}
    </div>
  );
}

function BlockPreview({ block }: { block: ChatArtifactPreviewBlock }) {
  switch (block.type) {
    case "heading": {
      const Tag = block.level === 1 ? "h2" : block.level === 2 ? "h3" : "h4";
      return <Tag className="text-base font-semibold">{block.text ?? ""}</Tag>;
    }
    case "paragraph":
      return (
        <p className="whitespace-pre-wrap text-sm text-muted-foreground">
          {block.text ?? ""}
        </p>
      );
    case "bullets":
      return (
        <ul className="list-disc space-y-1 pl-5 text-sm text-muted-foreground">
          {(block.items ?? []).map((item, index) => (
            <li key={index}>{item}</li>
          ))}
        </ul>
      );
    case "table":
      return (
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-left text-sm">
            <thead className="bg-muted/60">
              <tr>
                {(block.columns ?? []).map((column, index) => (
                  <th key={index} className="whitespace-nowrap px-2 py-1.5">
                    {column}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {(block.rows ?? []).map((row, rowIndex) => (
                <tr key={rowIndex} className="border-t">
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex} className="px-2 py-1.5 align-top">
                      {cell}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
    case "code":
      return (
        <pre className="overflow-auto rounded-md border bg-muted/40 p-3 font-mono text-xs">
          {block.text ?? ""}
        </pre>
      );
    default:
      return null;
  }
}

function SheetPreview({ sheet }: { sheet: ChatArtifactPreviewSheet }) {
  return (
    <section className="flex flex-col gap-2">
      <h3 className="text-sm font-medium">{sheet.name}</h3>
      <div className="overflow-x-auto rounded-md border">
        <table className="w-full text-left text-sm">
          <thead className="bg-muted/60">
            <tr>
              {sheet.columns.map((column, index) => (
                <th key={index} className="whitespace-nowrap px-2 py-1.5">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {sheet.rows.map((row, rowIndex) => (
              <tr key={rowIndex} className="border-t">
                {row.map((cell, cellIndex) => (
                  <td key={cellIndex} className="px-2 py-1.5 align-top">
                    {cell}
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

function formatPatchValue(value: unknown): string {
  if (value === null || value === undefined) {
    return "—";
  }

  if (typeof value === "string") {
    return value;
  }

  if (typeof value === "number" || typeof value === "boolean") {
    return String(value);
  }

  return JSON.stringify(value);
}

function isConfigPatchPreview(
  preview: ChatArtifactPreview | null | undefined,
): preview is ChatArtifactConfigPatchPreview {
  return preview?.category === "config_patch" && Array.isArray(preview.changes);
}

function ConfigPatchPreview({
  preview,
}: {
  preview: ChatArtifactConfigPatchPreview;
}) {
  const { t } = useTranslation(["views/chat"]);
  const observations = Object.entries(preview.observations ?? {});

  return (
    <div className="flex flex-col gap-4">
      {preview.rationale && (
        <section className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">
            {t("artifact.patch_rationale")}
          </h3>
          <p className="whitespace-pre-wrap text-sm text-muted-foreground">
            {preview.rationale}
          </p>
        </section>
      )}

      <section className="flex flex-col gap-2">
        <h3 className="text-sm font-medium">
          {t("artifact.patch_changes_title")}
        </h3>
        <div className="overflow-x-auto rounded-md border">
          <table className="w-full text-left text-sm">
            <thead className="bg-muted/60">
              <tr>
                <th className="whitespace-nowrap px-2 py-1.5">
                  {t("artifact.patch_path")}
                </th>
                <th className="whitespace-nowrap px-2 py-1.5">
                  {t("artifact.patch_before")}
                </th>
                <th className="whitespace-nowrap px-2 py-1.5">
                  {t("artifact.patch_after")}
                </th>
                <th className="whitespace-nowrap px-2 py-1.5">
                  {t("artifact.patch_reason")}
                </th>
              </tr>
            </thead>
            <tbody>
              {preview.changes.map((change) => (
                <tr key={change.path} className="border-t">
                  <td className="px-2 py-1.5 align-top font-mono text-xs">
                    {change.path}
                  </td>
                  <td className="px-2 py-1.5 align-top font-mono text-xs">
                    {formatPatchValue(change.before)}
                  </td>
                  <td className="px-2 py-1.5 align-top font-mono text-xs">
                    {formatPatchValue(change.after)}
                  </td>
                  <td className="px-2 py-1.5 align-top text-xs text-muted-foreground">
                    {change.reason ?? ""}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </section>

      {observations.length > 0 && (
        <section className="flex flex-col gap-1">
          <h3 className="text-sm font-medium">
            {t("artifact.patch_observations")}
          </h3>
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs text-muted-foreground">
            {observations.map(([key, value]) => (
              <div key={key} className="contents">
                <dt className="font-mono">{key}</dt>
                <dd className="font-mono">{formatPatchValue(value)}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}

      <p
        className={cn(
          "rounded-md border px-3 py-2 text-xs",
          preview.requires_restart
            ? "border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-400"
            : "text-muted-foreground",
        )}
      >
        {preview.requires_restart
          ? t("artifact.patch_restart_required", {
              fields: (preview.restart_fields ?? []).join(", "),
            })
          : t("artifact.patch_hot_applied")}
      </p>
    </div>
  );
}

function ArtifactPreview({ artifact }: { artifact: ChatArtifact }) {
  const { t } = useTranslation(["views/chat"]);
  const preview = artifact.preview;
  const contentUrl = chatArtifactContentUrl(artifact.id);
  // Only the document kinds need preview data to render. Media is served
  // directly from the content endpoint.
  const needsPreview =
    artifact.kind === "docx" ||
    artifact.kind === "xlsx" ||
    artifact.kind === "markdown" ||
    artifact.kind === "yaml" ||
    artifact.kind === "json";
  const canPreview =
    artifact.status === "ready" && (!needsPreview || !!preview);

  if (!canPreview) {
    return (
      <p className="text-sm text-muted-foreground">
        {artifact.status === "failed"
          ? t("artifact.preview_unavailable")
          : t("artifact.preview_pending")}
      </p>
    );
  }

  if (artifact.kind === "yaml" && isConfigPatchPreview(preview)) {
    return <ConfigPatchPreview preview={preview} />;
  }

  switch (artifact.kind) {
    case "video":
      return (
        <video
          key={artifact.id}
          controls
          className="w-full rounded-md border bg-black"
          src={contentUrl}
        >
          {t("artifact.video_unsupported")}
        </video>
      );
    case "image":
      return (
        <img
          key={artifact.id}
          src={contentUrl}
          alt={artifact.name}
          className="max-h-[70vh] w-full rounded-md border object-contain"
        />
      );
    case "pdf":
      return (
        <iframe
          key={artifact.id}
          src={contentUrl}
          title={artifact.name}
          className="h-[70vh] w-full rounded-md border"
        />
      );
    case "markdown":
    case "yaml":
    case "json":
      return preview?.text ? (
        <TextPreview text={preview.text} truncated={preview.truncated} />
      ) : (
        <p className="text-sm text-muted-foreground">
          {t("artifact.preview_unavailable")}
        </p>
      );
    case "docx":
      return preview?.blocks?.length ? (
        <div className="flex flex-col gap-3">
          {preview.blocks.map((block, index) => (
            <BlockPreview key={index} block={block} />
          ))}
          {preview.truncated && (
            <p className="text-xs text-muted-foreground">
              {t("artifact.preview_truncated")}
            </p>
          )}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          {t("artifact.preview_unavailable")}
        </p>
      );
    case "xlsx":
      return preview?.sheets?.length ? (
        <div className="flex flex-col gap-4">
          {preview.sheets.map((sheet) => (
            <SheetPreview key={sheet.name} sheet={sheet} />
          ))}
          {preview.truncated && (
            <p className="text-xs text-muted-foreground">
              {t("artifact.preview_truncated")}
            </p>
          )}
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">
          {t("artifact.preview_unavailable")}
        </p>
      );
    default:
      return (
        <p className="text-sm text-muted-foreground">
          {t("artifact.preview_unavailable")}
        </p>
      );
  }
}

/**
 * Show one artifact in a right-hand sheet on desktop and a full page on
 * mobile. Focus moves into the panel when it opens and returns to the trigger
 * when it closes.
 */
export function ChatArtifactPanel({
  artifact,
  open,
  onOpenChange,
  onDelete,
  onArtifactUpdated,
}: ChatArtifactPanelProps) {
  const { t } = useTranslation(["views/chat"]);
  const isAdmin = useIsAdmin();
  const contentRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLElement | null>(null);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const [deleteError, setDeleteError] = useState<string | null>(null);
  const [applying, setApplying] = useState(false);
  const [applyError, setApplyError] = useState<string | null>(null);
  const [patchStatus, setPatchStatus] = useState("pending");
  const [patchAppliedAt, setPatchAppliedAt] = useState<string | null>(null);
  const [patchBackupPath, setPatchBackupPath] = useState<string | null>(null);
  const [patchDrift, setPatchDrift] = useState<
    { path: string; expected: unknown; current: unknown }[]
  >([]);

  const patchPreview =
    artifact?.kind === "yaml" && isConfigPatchPreview(artifact.preview)
      ? artifact.preview
      : null;

  useEffect(() => {
    if (!open) return;

    const active = document.activeElement;
    triggerRef.current = active instanceof HTMLElement ? active : null;
    setDeleteError(null);
    const timer = window.setTimeout(() => contentRef.current?.focus(), 0);

    return () => {
      window.clearTimeout(timer);
      triggerRef.current?.focus?.();
    };
  }, [open]);

  useEffect(() => {
    const preview = artifact?.preview;

    if (!isConfigPatchPreview(preview)) {
      setPatchStatus("pending");
      setPatchAppliedAt(null);
      setPatchBackupPath(null);
    } else {
      setPatchStatus(preview.status ?? "pending");
      setPatchAppliedAt(preview.applied_at ?? null);
      setPatchBackupPath(preview.backup_path ?? null);
    }

    setApplyError(null);
    setPatchDrift([]);
  }, [artifact?.id, artifact?.preview]);

  if (!artifact) return null;

  const handleApplyPatch = async () => {
    if (!artifact || !patchPreview) return;

    setApplying(true);
    setApplyError(null);
    setPatchDrift([]);

    try {
      const result = await applyCameraTuningPatch(artifact.id);
      setPatchStatus(result.status);
      setPatchAppliedAt(result.applied_at);
      setPatchBackupPath(result.backup_path ?? null);
      onArtifactUpdated?.({
        ...artifact,
        preview: {
          ...(artifact.preview ?? {}),
          ...patchPreview,
          status: result.status,
          applied_at: result.applied_at,
          backup_path: result.backup_path ?? null,
          requires_restart: result.requires_restart,
          restart_fields: result.restart_fields,
        },
      });
    } catch (error) {
      if (axios.isAxiosError(error)) {
        const data = error.response?.data as
          | { drift?: { path: string; expected: unknown; current: unknown }[] }
          | undefined;

        if (error.response?.status === 409) {
          setApplyError(t("artifact.patch_apply_conflict"));
          setPatchDrift(data?.drift ?? []);
        } else {
          setApplyError(t("artifact.patch_apply_failed"));
        }
      } else {
        setApplyError(t("artifact.patch_apply_failed"));
      }
    } finally {
      setApplying(false);
    }
  };

  const handleDelete = async () => {
    if (!onDelete) return;
    setDeleting(true);
    setDeleteError(null);
    try {
      await onDelete(artifact);
      setConfirmDelete(false);
      onOpenChange(false);
    } catch {
      setDeleteError(t("artifact.delete_failed"));
    } finally {
      setDeleting(false);
    }
  };

  const content = (
    <div
      ref={contentRef}
      tabIndex={-1}
      className="flex flex-col gap-4 p-4 outline-none"
    >
      <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
        <div className="flex gap-1">
          <dt>{t("artifact.kind_label")}</dt>
          <dd>{t(`artifact.kind.${artifact.kind}`)}</dd>
        </div>
        <div className="flex gap-1">
          <dt>{t("artifact.status_label")}</dt>
          <dd>{t(`artifact.status.${artifact.status}`)}</dd>
        </div>
        {typeof artifact.size_bytes === "number" &&
          artifact.preview?.source !== "event_clip" && (
            <div className="flex gap-1">
              <dt>{t("artifact.size_label")}</dt>
              <dd>{getUnitSizeFromBytes(artifact.size_bytes)}</dd>
            </div>
          )}
      </dl>

      <ArtifactPreview artifact={artifact} />

      {patchPreview && (
        <section className="flex flex-col gap-2 rounded-md border p-3">
          {patchStatus === "applied" ? (
            <div className="flex flex-col gap-1 text-sm">
              <p className="flex items-center gap-2 font-medium">
                <FaCheck className="size-3.5 text-green-600 dark:text-green-400" />
                {t("artifact.patch_applied")}
              </p>
              {patchAppliedAt && (
                <p className="text-xs text-muted-foreground">
                  {t("artifact.patch_applied_at", {
                    time: new Date(patchAppliedAt).toLocaleString(),
                  })}
                </p>
              )}
              {patchBackupPath && (
                <p className="break-all text-xs text-muted-foreground">
                  {t("artifact.patch_backup", { path: patchBackupPath })}
                </p>
              )}
            </div>
          ) : isAdmin ? (
            <Button
              type="button"
              size="sm"
              className="self-start"
              disabled={applying}
              aria-label={t("artifact.patch_apply_aria", {
                name: artifact.name,
              })}
              onClick={() => void handleApplyPatch()}
            >
              {applying ? (
                <ActivityIndicator className="mr-2" size={14} />
              ) : (
                <FaCheck className="mr-2 size-3.5" />
              )}
              {applying
                ? t("artifact.patch_applying")
                : t("artifact.patch_apply")}
            </Button>
          ) : (
            <p className="text-xs text-muted-foreground">
              {t("artifact.patch_pending")}
            </p>
          )}

          {applyError && (
            <p className="text-sm text-destructive" role="alert">
              {applyError}
            </p>
          )}

          {patchDrift.length > 0 && (
            <ul className="list-disc space-y-1 pl-5 text-xs text-destructive">
              {patchDrift.map((entry) => (
                <li key={entry.path} className="break-all font-mono">
                  {t("artifact.patch_drift_path", {
                    path: entry.path,
                    expected: formatPatchValue(entry.expected),
                    current: formatPatchValue(entry.current),
                  })}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      {deleteError && (
        <p className="text-sm text-destructive" role="alert">
          {deleteError}
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        {artifact.status === "ready" && (
          <Button asChild variant="outline" size="sm">
            <a href={chatArtifactContentUrl(artifact.id, true)}>
              <FaDownload className="mr-2 size-3.5" />
              {t("artifact.download")}
            </a>
          </Button>
        )}
        {onDelete && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            className="text-destructive"
            onClick={() => setConfirmDelete(true)}
          >
            <FaTrash className="mr-2 size-3.5" />
            {t("artifact.delete")}
          </Button>
        )}
      </div>

      <AlertDialog open={confirmDelete} onOpenChange={setConfirmDelete}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {t("artifact.delete_confirm_title")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {t("artifact.delete_confirm_body", { name: artifact.name })}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={deleting}>
              {t("artifact.cancel")}
            </AlertDialogCancel>
            <AlertDialogAction
              className={cn(buttonVariants({ variant: "destructive" }))}
              disabled={deleting}
              onClick={(event) => {
                event.preventDefault();
                void handleDelete();
              }}
            >
              {deleting ? (
                <ActivityIndicator className="mr-2" size={14} />
              ) : null}
              {t("artifact.delete")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );

  return (
    <PlatformAwareSheet
      trigger={<span />}
      title={artifact.name}
      content={content}
      contentClassName="w-full sm:max-w-xl"
      open={open}
      onOpenChange={onOpenChange}
    />
  );
}
