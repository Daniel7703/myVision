import { useCallback, useEffect, useMemo, useState } from "react";
import axios from "axios";
import { useTranslation } from "react-i18next";
import { toast } from "sonner";
import { LuCheck, LuPlus, LuRefreshCcw, LuTrash2 } from "react-icons/lu";

import ActivityIndicator from "@/components/indicators/activity-indicator";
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
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { formatUnixTimestampToDateTime } from "@/utils/dateUtil";
import type {
  PhoneCameraCreateResponse,
  PhoneCameraList,
  PhoneCameraPairingResponse,
  PhoneCameraSummary,
} from "@/types/phoneCamera";
import PhoneCameraLimits from "./PhoneCameraLimits";
import PhonePairingPanel from "./PhonePairingPanel";
import { errorMessage } from "./phoneUtils";

type PhoneCameraPanelProps = {
  onChanged?: () => void;
  onDone?: () => void;
  showCreate?: boolean;
};

type PanelView = "list" | "create" | "pairing" | "detail";
type ConfirmAction = "revoke" | "delete" | null;

export default function PhoneCameraPanel({
  onChanged,
  onDone,
  showCreate = true,
}: PhoneCameraPanelProps) {
  const { t } = useTranslation(["views/settings", "common"]);
  const [view, setView] = useState<PanelView>("list");
  const [cameras, setCameras] = useState<PhoneCameraSummary[]>([]);
  const [selected, setSelected] = useState<PhoneCameraSummary | null>(null);
  const [pairing, setPairing] = useState<PhoneCameraPairingResponse | null>(
    null,
  );
  const [name, setName] = useState("");
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [confirmAction, setConfirmAction] = useState<ConfirmAction>(null);

  const fetchCameras = useCallback(async () => {
    setLoading(true);
    setLoadError(false);
    try {
      const response = await axios.get<PhoneCameraList>("phone_camera");
      setCameras(response.data.cameras);
    } catch {
      setLoadError(true);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    fetchCameras();
  }, [fetchCameras]);

  const replaceCamera = useCallback((camera: PhoneCameraSummary) => {
    setCameras((current) => {
      const next = current.filter((item) => item.camera !== camera.camera);
      return [...next, camera].sort((a, b) => a.camera.localeCompare(b.camera));
    });
    setSelected(camera);
  }, []);

  const handleCreate = useCallback(async () => {
    const cameraName = name.trim();
    if (!cameraName) {
      return;
    }

    setBusy(true);
    try {
      const response = await axios.post<PhoneCameraCreateResponse>(
        "phone_camera",
        {
          name: cameraName,
        },
      );
      replaceCamera(response.data.camera);
      setPairing(response.data);
      setView("pairing");
      onChanged?.();
      toast.success(t("phoneCamera.createSuccess"));
    } catch (error) {
      toast.error(t("phoneCamera.createError"), {
        description: errorMessage(error),
      });
    } finally {
      setBusy(false);
    }
  }, [name, onChanged, replaceCamera, t]);

  const handleRepair = useCallback(async () => {
    if (!selected) {
      return;
    }

    const repairing = !selected.configured;
    setBusy(true);
    try {
      const response = await axios.post<PhoneCameraPairingResponse>(
        `phone_camera/${selected.camera}/pairing`,
      );
      replaceCamera(response.data.camera);
      setPairing(response.data);
      setView("pairing");
      toast.success(
        t(
          repairing ? "phoneCamera.repairSuccess" : "phoneCamera.rePairSuccess",
        ),
      );
    } catch (error) {
      toast.error(
        t(repairing ? "phoneCamera.repairError" : "phoneCamera.pairError"),
        {
          description: errorMessage(error),
        },
      );
    } finally {
      setBusy(false);
    }
  }, [replaceCamera, selected, t]);

  const handleConfirm = useCallback(async () => {
    if (!selected || !confirmAction) {
      return;
    }

    const action = confirmAction;
    setConfirmAction(null);
    setBusy(true);

    try {
      if (action === "revoke") {
        const response = await axios.post<{ camera: PhoneCameraSummary }>(
          `phone_camera/${selected.camera}/revoke`,
        );
        replaceCamera(response.data.camera);
        onChanged?.();
        toast.success(t("phoneCamera.revokeSuccess"));
      } else {
        await axios.delete(`phone_camera/${selected.camera}`);
        setSelected(null);
        setPairing(null);
        setView("list");
        await fetchCameras();
        onChanged?.();
        toast.success(t("phoneCamera.deleteSuccess"));
      }
    } catch (error) {
      toast.error(
        action === "revoke"
          ? t("phoneCamera.revokeError")
          : t("phoneCamera.deleteError"),
        { description: errorMessage(error) },
      );
    } finally {
      setBusy(false);
    }
  }, [confirmAction, fetchCameras, onChanged, replaceCamera, selected, t]);

  const statusLabel = useMemo(() => {
    if (!selected) {
      return "";
    }
    if (!selected.configured) {
      return t("phoneCamera.notConfigured");
    }
    if (selected.online) {
      return t("phoneCamera.online");
    }
    return selected.never_published
      ? t("phoneCamera.neverPublished")
      : t("phoneCamera.offline");
  }, [selected, t]);

  const handlePairingDone = useCallback(() => {
    setPairing(null);
    setSelected(null);
    setView("list");
    onDone?.();
  }, [onDone]);

  const handlePairingManage = useCallback(() => {
    setPairing(null);
    setView(selected ? "detail" : "list");
  }, [selected]);

  if (view === "pairing" && pairing) {
    return (
      <PhonePairingPanel
        pairing={pairing}
        onDone={handlePairingDone}
        onManage={handlePairingManage}
      />
    );
  }

  return (
    <div className="space-y-4">
      {view === "list" && (
        <>
          <div className="flex items-center justify-between gap-2">
            {showCreate && (
              <Button
                variant="select"
                className="flex items-center gap-2"
                onClick={() => {
                  setName("");
                  setView("create");
                }}
              >
                <LuPlus className="h-4 w-4" />
                {t("phoneCamera.add")}
              </Button>
            )}
            <Button
              variant="ghost"
              size="icon"
              className={showCreate ? undefined : "ml-auto"}
              onClick={fetchCameras}
              disabled={loading}
              aria-label={t("phoneCamera.refresh")}
            >
              <LuRefreshCcw className="h-4 w-4" />
            </Button>
          </div>

          {loading && (
            <div className="flex justify-center py-8">
              <ActivityIndicator />
            </div>
          )}

          {!loading && loadError && (
            <div className="rounded-lg border border-destructive/40 p-4 text-sm">
              <p>{t("phoneCamera.loadError")}</p>
              <Button variant="link" onClick={fetchCameras} className="px-0">
                {t("phoneCamera.refresh")}
              </Button>
            </div>
          )}

          {!loading && !loadError && cameras.length === 0 && (
            <p
              className="rounded-lg bg-secondary p-4 text-sm text-muted-foreground"
              data-testid="phone-camera-empty"
            >
              {t("phoneCamera.empty")}
            </p>
          )}

          {!loading && !loadError && cameras.length > 0 && (
            <div className="space-y-2" data-testid="phone-camera-list">
              {cameras.map((camera) => (
                <div
                  key={camera.camera}
                  className="flex items-center justify-between gap-3 rounded-lg border border-border/60 p-3"
                  data-testid={`phone-camera-item-${camera.camera}`}
                >
                  <div className="min-w-0 space-y-1">
                    <p className="truncate font-medium">{camera.camera}</p>
                    <p className="text-sm text-muted-foreground">
                      {!camera.configured
                        ? t("phoneCamera.notConfigured")
                        : camera.online
                          ? t("phoneCamera.online")
                          : camera.never_published
                            ? t("phoneCamera.neverPublished")
                            : t("phoneCamera.offline")}
                    </p>
                    {!camera.configured && (
                      <p className="text-xs text-amber-600 dark:text-amber-400">
                        {t("phoneCamera.repairConfigHint")}
                      </p>
                    )}
                    <p className="text-xs text-muted-foreground">
                      {camera.paired
                        ? t("phoneCamera.paired")
                        : t("phoneCamera.notPaired")}
                      {" · "}
                      {camera.last_publish_at
                        ? formatUnixTimestampToDateTime(camera.last_publish_at)
                        : t("phoneCamera.neverPublished")}
                    </p>
                  </div>
                  <div className="flex shrink-0 gap-2">
                    <Button
                      size="sm"
                      variant="select"
                      onClick={() => {
                        setSelected(camera);
                        setView("detail");
                      }}
                    >
                      {t("phoneCamera.manage")}
                    </Button>
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => {
                        setSelected(camera);
                        setView("detail");
                      }}
                    >
                      {camera.configured
                        ? t("phoneCamera.pair")
                        : t("phoneCamera.repairConfig")}
                    </Button>
                  </div>
                </div>
              ))}
            </div>
          )}

          <PhoneCameraLimits />
        </>
      )}

      {view === "create" && (
        <>
          <div className="space-y-2">
            <Label htmlFor="phone-camera-name">
              {t("phoneCamera.nameLabel")}
            </Label>
            <Input
              id="phone-camera-name"
              value={name}
              onChange={(event) => setName(event.target.value)}
              placeholder={t("phoneCamera.namePlaceholder")}
              maxLength={64}
              autoFocus
            />
            <p className="text-sm text-muted-foreground">
              {t("phoneCamera.nameHint")}
            </p>
          </div>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setView("list")}>
              {t("phoneCamera.cancel")}
            </Button>
            <Button
              variant="select"
              onClick={handleCreate}
              disabled={busy || !name.trim()}
            >
              {busy ? t("phoneCamera.creating") : t("phoneCamera.create")}
            </Button>
          </div>
        </>
      )}

      {view === "detail" && selected && (
        <>
          <div className="flex items-center justify-between gap-2">
            <h3 className="text-lg font-semibold">{selected.camera}</h3>
            <span
              className={
                !selected.configured
                  ? "flex items-center gap-1 text-sm text-amber-600 dark:text-amber-400"
                  : selected.online
                    ? "flex items-center gap-1 text-sm text-green-500"
                    : "text-sm text-muted-foreground"
              }
            >
              {selected.online && selected.configured && (
                <LuCheck className="h-4 w-4" />
              )}
              {statusLabel}
            </span>
          </div>

          {!selected.configured && (
            <p className="rounded-md border border-amber-500/40 bg-amber-500/10 p-3 text-sm">
              {t("phoneCamera.repairConfigHint")}
            </p>
          )}

          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2 rounded-lg bg-secondary p-4 text-sm">
            <dt className="text-muted-foreground">
              {t("phoneCamera.lastPublished")}
            </dt>
            <dd>
              {selected.last_publish_at
                ? formatUnixTimestampToDateTime(selected.last_publish_at)
                : t("phoneCamera.neverPublished")}
            </dd>
            <dt className="text-muted-foreground">{t("phoneCamera.paired")}</dt>
            <dd>
              {selected.paired
                ? t("phoneCamera.paired")
                : t("phoneCamera.notPaired")}
            </dd>
            <dt className="text-muted-foreground">
              {t("phoneCamera.version")}
            </dt>
            <dd>{selected.version}</dd>
          </dl>

          <div className="flex flex-wrap gap-2">
            <Button
              variant="select"
              onClick={handleRepair}
              disabled={busy}
              className="flex items-center gap-2"
            >
              <LuRefreshCcw className="h-4 w-4" />
              {busy
                ? t("phoneCamera.working")
                : selected.configured
                  ? t("phoneCamera.rePair")
                  : t("phoneCamera.repairConfig")}
            </Button>
            <Button
              variant="outline"
              onClick={() => setConfirmAction("revoke")}
              disabled={busy}
            >
              {t("phoneCamera.revoke")}
            </Button>
            <Button
              variant="destructive"
              onClick={() => setConfirmAction("delete")}
              disabled={busy}
              className="flex items-center gap-2"
            >
              <LuTrash2 className="h-4 w-4" />
              {t("phoneCamera.delete")}
            </Button>
          </div>

          <PhoneCameraLimits />

          <div className="flex justify-end">
            <Button
              variant="ghost"
              onClick={() => {
                setSelected(null);
                setView("list");
                fetchCameras();
              }}
            >
              {t("phoneCamera.back")}
            </Button>
          </div>
        </>
      )}

      <AlertDialog
        open={confirmAction !== null}
        onOpenChange={(next) => !next && setConfirmAction(null)}
      >
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>
              {confirmAction === "delete"
                ? t("phoneCamera.deleteConfirmTitle")
                : t("phoneCamera.revokeConfirmTitle")}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {confirmAction === "delete"
                ? t("phoneCamera.deleteConfirmDescription")
                : t("phoneCamera.revokeConfirmDescription")}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>{t("phoneCamera.cancel")}</AlertDialogCancel>
            <AlertDialogAction onClick={handleConfirm}>
              {t("phoneCamera.confirm")}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}
