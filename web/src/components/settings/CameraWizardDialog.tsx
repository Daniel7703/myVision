import StepIndicator from "@/components/indicators/StepIndicator";
import ActivityIndicator from "@/components/indicators/activity-indicator";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { RadioGroup, RadioGroupItem } from "@/components/ui/radio-group";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useTranslation } from "react-i18next";
import { useCallback, useState, useEffect, useReducer, useMemo } from "react";
import { LuEye, LuEyeOff, LuInfo } from "react-icons/lu";
import { toast } from "sonner";
import useSWR from "swr";
import axios from "axios";
import Step1NameCamera from "@/components/settings/wizard/Step1NameCamera";
import Step2ProbeOrSnapshot from "@/components/settings/wizard/Step2ProbeOrSnapshot";
import Step3StreamConfig from "@/components/settings/wizard/Step3StreamConfig";
import Step4Validation from "@/components/settings/wizard/Step4Validation";
import type {
  WizardFormData,
  CameraConfigData,
  ConfigSetBody,
  BrandAccount,
  BrandAccountMode,
  BrandCapability,
  BrandDiscoveredDevice,
  BrandProvider,
} from "@/types/cameraWizard";
import { BRAND_SAVED_CREDENTIAL } from "@/types/cameraWizard";
import { createLocalVideoCamera } from "@/api/localVideos";
import { createLocalCamera } from "@/api/localCamera";
import {
  createBrandCamera,
  discoverBrandDevices,
  fetchBrandAccounts,
  fetchBrandProviders,
  saveBrandAccount,
} from "@/api/brandCamera";
import BrowserCameraPublisher from "@/components/settings/local/BrowserCameraPublisher";
import PhonePairingPanel from "@/components/settings/phone/PhonePairingPanel";
import { errorMessage } from "@/components/settings/phone/phoneUtils";
import type { PhoneCameraPairingResponse } from "@/types/phoneCamera";
import {
  processCameraName,
  calculateDetectDimensions,
  hevcRecordingStreamId,
} from "@/utils/cameraUtil";
import { cn } from "@/lib/utils";

type WizardState = {
  wizardData: Partial<WizardFormData>;
  shouldNavigateNext: boolean;
};

type WizardAction =
  | { type: "UPDATE_DATA"; payload: Partial<WizardFormData> }
  | { type: "UPDATE_AND_NEXT"; payload: Partial<WizardFormData> }
  | { type: "RESET_NAVIGATE" }
  | { type: "RESET_ALL" };

const wizardReducer = (
  state: WizardState,
  action: WizardAction,
): WizardState => {
  switch (action.type) {
    case "UPDATE_DATA":
      return {
        ...state,
        wizardData: { ...state.wizardData, ...action.payload },
      };
    case "UPDATE_AND_NEXT":
      return {
        wizardData: { ...state.wizardData, ...action.payload },
        shouldNavigateNext: true,
      };
    case "RESET_NAVIGATE":
      return { ...state, shouldNavigateNext: false };
    case "RESET_ALL":
      return {
        wizardData: { streams: [] },
        shouldNavigateNext: false,
      };
    default:
      return state;
  }
};

const STEPS = [
  "cameraWizard.steps.nameAndConnection",
  "cameraWizard.steps.probeOrSnapshot",
  "cameraWizard.steps.streamConfiguration",
  "cameraWizard.steps.validationAndTesting",
];

const BRAND_STEPS = [
  "cameraWizard.brand.steps.provider",
  "cameraWizard.brand.steps.account",
  "cameraWizard.brand.steps.device",
  "cameraWizard.brand.steps.name",
];

const BRAND_CAPABILITIES: BrandCapability[] = [
  "discovery",
  "live_stream",
  "event_clips",
];

type CameraWizardDialogProps = {
  open: boolean;
  onClose: () => void;
  // lets callers reuse what was probed here instead of probing again
  onCameraAdded?: (camera: { name: string; detectCodec?: string }) => void;
};

type BrowserPublishSession = {
  camera: string;
  token: string;
  publishPath: string;
  expiresAt?: number;
};

export default function CameraWizardDialog({
  open,
  onClose,
  onCameraAdded,
}: CameraWizardDialogProps) {
  const { t } = useTranslation(["views/settings"]);
  const { mutate: updateConfig } = useSWR("config");
  const [currentStep, setCurrentStep] = useState(0);
  const [isLoading, setIsLoading] = useState(false);
  const [phonePairing, setPhonePairing] =
    useState<PhoneCameraPairingResponse | null>(null);
  const [browserPublish, setBrowserPublish] =
    useState<BrowserPublishSession | null>(null);
  const [state, dispatch] = useReducer(wizardReducer, {
    wizardData: { streams: [] },
    shouldNavigateNext: false,
  });
  const [brandStep, setBrandStep] = useState(0);

  const isBrand = state.wizardData.sourceType === "brand";

  // Reset wizard when opened
  useEffect(() => {
    if (open) {
      setCurrentStep(0);
      setBrandStep(0);
      setPhonePairing(null);
      setBrowserPublish(null);
      dispatch({ type: "RESET_ALL" });
    }
  }, [open]);

  const handleClose = useCallback(() => {
    setCurrentStep(0);
    setBrandStep(0);
    setPhonePairing(null);
    setBrowserPublish(null);
    dispatch({ type: "RESET_ALL" });
    onClose();
  }, [onClose]);

  const onUpdate = useCallback((data: Partial<WizardFormData>) => {
    dispatch({ type: "UPDATE_DATA", payload: data });
  }, []);

  // The brand flow owns its own steps, so leaving it only resets the source
  // type and keeps everything else the wizard already collected.
  const enterBrandFlow = useCallback(() => {
    dispatch({
      type: "UPDATE_DATA",
      payload: {
        sourceType: "brand",
        brandAccountMode: "new",
        brandCredentials: {},
      },
    });
    setBrandStep(0);
  }, []);

  const leaveBrandFlow = useCallback(() => {
    dispatch({
      type: "UPDATE_DATA",
      payload: {
        sourceType: "network",
        brandProviderId: undefined,
        brandAccountId: undefined,
        brandCredentials: undefined,
        brandDevices: undefined,
        brandDeviceId: undefined,
      },
    });
    setBrandStep(0);
  }, []);

  const handleBrandCreated = useCallback(
    (cameraName: string) => {
      onCameraAdded?.({ name: cameraName });
      toast.success(t("cameraWizard.brand.createSuccess", { cameraName }), {
        position: "top-center",
      });
      updateConfig();
      handleClose();
    },
    [handleClose, onCameraAdded, t, updateConfig],
  );

  const canProceedToNext = useCallback((): boolean => {
    switch (currentStep) {
      case 0:
        // Step 1: Can proceed if camera name is set
        return !!state.wizardData.cameraName;
      case 1:
        // Step 2: Can proceed if at least one stream exists (from probe or manual test)
        return (state.wizardData.streams?.length ?? 0) > 0;
      case 2: {
        // Step 3: requires a detect stream; if PTZ is enabled, also require
        // ONVIF host + port (fields are pre-filled but the user may clear them)
        const hasDetect = !!(
          state.wizardData.streams?.some((stream) =>
            stream.roles.includes("detect"),
          ) ?? false
        );
        const onvif = state.wizardData.onvif;
        const onvifOk =
          !onvif?.enabled || (!!onvif.host?.trim() && !!onvif.port);
        return hasDetect && onvifOk;
      }
      case 3:
        // Step 4: Always can proceed from final step (save will be handled there)
        return true;
      default:
        return false;
    }
  }, [currentStep, state.wizardData]);

  const handleNext = useCallback(
    (data?: Partial<WizardFormData>) => {
      if (data) {
        // Atomic update and navigate
        dispatch({ type: "UPDATE_AND_NEXT", payload: data });
      } else {
        // Just navigate
        if (currentStep < STEPS.length - 1 && canProceedToNext()) {
          setCurrentStep((s) => s + 1);
        }
      }
    },
    [currentStep, canProceedToNext],
  );

  const handleBack = () => {
    if (currentStep > 0) {
      if (
        (state.wizardData.sourceType === "local_video" ||
          state.wizardData.sourceType === "local_device" ||
          state.wizardData.sourceType === "phone") &&
        currentStep === STEPS.length - 1
      ) {
        setCurrentStep(0);
        return;
      }
      setCurrentStep(currentStep - 1);
    }
  };

  // Handle navigation after atomic update
  useEffect(() => {
    if (state.shouldNavigateNext) {
      if (
        (state.wizardData.sourceType === "local_video" ||
          state.wizardData.sourceType === "local_device" ||
          state.wizardData.sourceType === "phone") &&
        currentStep === 0
      ) {
        setCurrentStep(STEPS.length - 1);
      } else if (currentStep < STEPS.length - 1 && canProceedToNext()) {
        setCurrentStep((s) => s + 1);
      }
      dispatch({ type: "RESET_NAVIGATE" });
    }
  }, [
    state.shouldNavigateNext,
    state.wizardData.sourceType,
    currentStep,
    canProceedToNext,
  ]);

  // Handle wizard save
  const handleSave = useCallback(
    (wizardData: WizardFormData) => {
      if (wizardData.sourceType === "phone") {
        if (!wizardData.cameraName) {
          toast.error(t("cameraWizard.save.localInvalid"));
          return;
        }

        const { finalCameraName } = processCameraName(wizardData.cameraName);
        setIsLoading(true);

        axios
          .post<PhoneCameraPairingResponse>("phone_camera", {
            name: finalCameraName,
          })
          .then((response) => {
            setPhonePairing(response.data);
            onCameraAdded?.({ name: finalCameraName });
            toast.success(t("phoneCamera.createSuccess"), {
              position: "top-center",
            });
            updateConfig();
          })
          .catch((error) => {
            toast.error(t("phoneCamera.createError"), {
              description: errorMessage(error),
              position: "top-center",
            });
          })
          .finally(() => {
            setIsLoading(false);
          });
        return;
      }

      if (wizardData.sourceType === "local_device") {
        const mode = wizardData.localCameraMode ?? "device";
        if (
          !wizardData.cameraName ||
          (mode === "device" && !wizardData.localCameraDevicePath)
        ) {
          toast.error(t("cameraWizard.save.localInvalid"));
          return;
        }

        const { finalCameraName } = processCameraName(wizardData.cameraName);
        setIsLoading(true);

        createLocalCamera({
          name: finalCameraName,
          kind: mode,
          ...(mode === "device" && wizardData.localCameraDevicePath
            ? { device: wizardData.localCameraDevicePath }
            : {}),
        })
          .then((response) => {
            if (!response.success) {
              throw new Error(
                response.camera?.error ||
                  t("cameraWizard.save.localCameraFailure"),
              );
            }

            onCameraAdded?.({ name: finalCameraName });

            if (mode === "browser") {
              if (
                !response.device_token ||
                !response.publish_path ||
                !response.expires_at
              ) {
                throw new Error(t("cameraWizard.save.browserTokenMissing"));
              }

              setBrowserPublish({
                camera: finalCameraName,
                token: response.device_token,
                publishPath: response.publish_path,
                expiresAt: response.expires_at,
              });
              toast.success(t("cameraWizard.save.browserSuccess"), {
                position: "top-center",
              });
            } else {
              toast.success(
                t("cameraWizard.save.localDeviceSuccess", {
                  cameraName: finalCameraName,
                }),
                { position: "top-center" },
              );
              updateConfig();
              onClose();
            }
          })
          .catch((error) => {
            const apiError = error as {
              response?: { data?: { message?: string; detail?: string } };
              message?: string;
            };

            toast.error(
              t("toast.save.error.title", {
                errorMessage:
                  apiError.response?.data?.message ||
                  apiError.response?.data?.detail ||
                  apiError.message ||
                  t("cameraWizard.save.localCameraFailure"),
                ns: "common",
              }),
              { position: "top-center" },
            );
          })
          .finally(() => {
            setIsLoading(false);
          });
        return;
      }

      if (wizardData.sourceType === "local_video") {
        if (!wizardData.cameraName || !wizardData.localVideoPath) {
          toast.error(t("cameraWizard.save.localInvalid"));
          return;
        }

        const { finalCameraName, friendlyName } = processCameraName(
          wizardData.cameraName,
        );
        setIsLoading(true);

        createLocalVideoCamera({
          name: finalCameraName,
          path: wizardData.localVideoPath,
          ...(friendlyName && { friendly_name: friendlyName }),
        })
          .then((response) => {
            if (!response.success) {
              throw new Error(response.message);
            }

            onCameraAdded?.({ name: finalCameraName });
            toast.success(
              t(
                response.source_type === "directory"
                  ? "cameraWizard.save.localDirectorySuccess"
                  : "cameraWizard.save.localSuccess",
                {
                  cameraName: friendlyName || finalCameraName,
                  fileCount: response.file_count ?? 0,
                },
              ),
              { position: "top-center" },
            );

            updateConfig();
            onClose();
          })
          .catch((error) => {
            const apiError = error as {
              response?: { data?: { message?: string; detail?: string } };
              message?: string;
            };
            const errorMessage =
              apiError.response?.data?.message ||
              apiError.response?.data?.detail ||
              apiError.message ||
              "Unknown error";

            toast.error(
              t("toast.save.error.title", {
                errorMessage,
                ns: "common",
              }),
              { position: "top-center" },
            );
          })
          .finally(() => {
            setIsLoading(false);
          });
        return;
      }

      if (!wizardData.cameraName || !wizardData.streams) {
        toast.error("Invalid wizard data");
        return;
      }

      setIsLoading(true);

      // Process camera name and friendly name
      const { finalCameraName, friendlyName } = processCameraName(
        wizardData.cameraName,
      );

      // re-checked here: roles and codecs may have changed since it was set
      const appleCompatibility =
        !!wizardData.appleCompatibility &&
        !!hevcRecordingStreamId(wizardData.streams);

      // Convert wizard data to Frigate config format
      const configData: CameraConfigData = {
        cameras: {
          [finalCameraName]: {
            enabled: true,
            ...(friendlyName && { friendly_name: friendlyName }),
            ffmpeg: {
              ...(appleCompatibility && { apple_compatibility: true }),
              inputs: wizardData.streams.map((stream, index) => {
                if (stream.restream) {
                  const go2rtcStreamName =
                    wizardData.streams!.length === 1
                      ? finalCameraName
                      : `${finalCameraName}_${index + 1}`;
                  return {
                    path: `rtsp://127.0.0.1:8554/${go2rtcStreamName}`,
                    input_args: "preset-rtsp-restream",
                    roles: stream.roles,
                  };
                } else {
                  return {
                    path: stream.url,
                    roles: stream.roles,
                  };
                }
              }),
            },
          },
        },
      };

      // Calculate detect dimensions from the detect stream's probed resolution
      const detectStream = wizardData.streams.find((stream) =>
        stream.roles.includes("detect"),
      );
      if (detectStream?.testResult?.resolution) {
        const [streamWidth, streamHeight] = detectStream.testResult.resolution
          .split("x")
          .map(Number);
        if (streamWidth > 0 && streamHeight > 0) {
          const detectDimensions = calculateDetectDimensions(
            streamWidth,
            streamHeight,
          );
          if (detectDimensions) {
            configData.cameras[finalCameraName].detect = detectDimensions;
          }
        }
      }

      // Add live.streams configuration for go2rtc streams
      if (wizardData.streams && wizardData.streams.length > 0) {
        configData.cameras[finalCameraName].live = {
          streams: {},
        };
        wizardData.streams.forEach((_, index) => {
          const go2rtcStreamName =
            wizardData.streams!.length === 1
              ? finalCameraName
              : `${finalCameraName}_${index + 1}`;
          configData.cameras[finalCameraName].live!.streams[
            `Stream ${index + 1}`
          ] = go2rtcStreamName;
        });
      }

      // Write the ONVIF section when PTZ controls are enabled
      if (wizardData.onvif?.enabled && wizardData.onvif.host.trim()) {
        configData.cameras[finalCameraName].onvif = {
          host: wizardData.onvif.host.trim(),
          port: wizardData.onvif.port,
          ...(wizardData.onvif.user?.trim() && {
            user: wizardData.onvif.user.trim(),
          }),
          ...(wizardData.onvif.password && {
            password: wizardData.onvif.password,
          }),
        };
      }

      const requestBody: ConfigSetBody = {
        requires_restart: 1,
        config_data: configData,
        update_topic: `config/cameras/${finalCameraName}/add`,
      };

      axios
        .put("config/set", requestBody)
        .then((response) => {
          if (response.status === 200) {
            onCameraAdded?.({
              name: finalCameraName,
              detectCodec: wizardData.streams?.find((stream) =>
                stream.roles.includes("detect"),
              )?.testResult?.videoCodec,
            });

            // Configure go2rtc streams for all streams
            if (wizardData.streams && wizardData.streams.length > 0) {
              const go2rtcStreams: Record<string, string[]> = {};

              wizardData.streams.forEach((stream, index) => {
                // Use camera name with index suffix for multiple streams
                const streamName =
                  wizardData.streams!.length === 1
                    ? finalCameraName
                    : `${finalCameraName}_${index + 1}`;

                const streamUrl = stream.useFfmpeg
                  ? `ffmpeg:${stream.url}`
                  : stream.url;

                if (wizardData.hasBackchannel ?? false) {
                  // Add two streams: one with #backchannel=0 and one without
                  // in order to avoid taking control of the microphone during connections
                  go2rtcStreams[streamName] = [
                    `${streamUrl}#backchannel=0`,
                    streamUrl,
                  ];
                } else {
                  // Add single stream as normal
                  go2rtcStreams[streamName] = [streamUrl];
                }
              });

              if (Object.keys(go2rtcStreams).length > 0) {
                // Update frigate go2rtc config for persistence
                const go2rtcConfigData = {
                  go2rtc: {
                    streams: go2rtcStreams,
                  },
                };

                const go2rtcRequestBody = {
                  requires_restart: 0,
                  config_data: go2rtcConfigData,
                };

                axios
                  .put("config/set", go2rtcRequestBody)
                  .then(() => {
                    // also update the running go2rtc instance for immediate effect
                    const updatePromises = Object.entries(go2rtcStreams).map(
                      ([streamName, urls]) =>
                        axios.put(
                          `go2rtc/streams/${streamName}?src=${encodeURIComponent(urls[0])}`,
                        ),
                    );

                    Promise.allSettled(updatePromises).then(() => {
                      toast.success(
                        t("cameraWizard.save.success", {
                          cameraName: friendlyName || finalCameraName,
                        }),
                        { position: "top-center" },
                      );
                      updateConfig();
                      onClose();
                    });
                  })
                  .catch(() => {
                    // log the error but don't fail the entire save
                    toast.warning(
                      t("cameraWizard.save.failure", {
                        cameraName: friendlyName || finalCameraName,
                      }),
                      { position: "top-center" },
                    );
                    updateConfig();
                    onClose();
                  });
              } else {
                // No valid streams found
                toast.success(
                  t("cameraWizard.save.failure", {
                    cameraName: friendlyName || finalCameraName,
                  }),
                  { position: "top-center" },
                );
                updateConfig();
                onClose();
              }
            } else {
              toast.success(
                t("cameraWizard.save.success", {
                  cameraName: friendlyName || finalCameraName,
                }),
                { position: "top-center" },
              );
              updateConfig();
              onClose();
            }
          } else {
            throw new Error(response.statusText);
          }
        })
        .catch((error) => {
          const apiError = error as {
            response?: { data?: { message?: string; detail?: string } };
            message?: string;
          };
          const errorMessage =
            apiError.response?.data?.message ||
            apiError.response?.data?.detail ||
            apiError.message ||
            "Unknown error";

          toast.error(
            t("toast.save.error.title", {
              errorMessage,
              ns: "common",
            }),
            { position: "top-center" },
          );
        })
        .finally(() => {
          setIsLoading(false);
        });
    },
    [updateConfig, t, onClose, onCameraAdded],
  );

  return (
    <Dialog open={open} onOpenChange={handleClose}>
      <DialogContent
        className={cn(
          "scrollbar-container max-h-[90dvh] max-w-3xl overflow-y-auto",
        )}
        onInteractOutside={(e) => {
          e.preventDefault();
        }}
      >
        {!phonePairing && !browserPublish && (
          <StepIndicator
            steps={isBrand ? BRAND_STEPS : STEPS}
            currentStep={isBrand ? brandStep : currentStep}
            variant="dots"
            className="mb-4 justify-start"
          />
        )}
        <DialogHeader>
          <DialogTitle>
            {browserPublish
              ? t("cameraWizard.browserCamera.title")
              : phonePairing
                ? t("phoneCamera.title")
                : isBrand
                  ? t("cameraWizard.brand.title")
                  : t("cameraWizard.title")}
          </DialogTitle>
          {!phonePairing &&
            !browserPublish &&
            currentStep === 0 &&
            !isBrand && (
              <DialogDescription>
                {t("cameraWizard.description")}
              </DialogDescription>
            )}
          {isBrand && (
            <DialogDescription>
              {brandStepTitle(t, brandStep)}
            </DialogDescription>
          )}
        </DialogHeader>

        {!phonePairing &&
          !isBrand &&
          currentStep > 0 &&
          state.wizardData.cameraName && (
            <div className="text-center text-primary-variant md:text-start">
              {state.wizardData.cameraName}
            </div>
          )}

        <div className="pb-4">
          <div className="size-full">
            {browserPublish ? (
              <div data-testid="browser-publish-view">
                <BrowserCameraPublisher
                  camera={browserPublish.camera}
                  token={browserPublish.token}
                  publishPath={browserPublish.publishPath}
                  expiresAt={browserPublish.expiresAt}
                  onDone={() => {
                    updateConfig();
                    handleClose();
                  }}
                />
              </div>
            ) : phonePairing ? (
              <div data-testid="phone-pairing-view">
                <PhonePairingPanel
                  pairing={phonePairing}
                  onDone={handleClose}
                  onManage={() => {
                    setPhonePairing(null);
                    setCurrentStep(0);
                  }}
                />
              </div>
            ) : isBrand ? (
              <div data-testid="brand-camera-wizard">
                <BrandCameraWizard
                  step={brandStep}
                  onStepChange={setBrandStep}
                  wizardData={state.wizardData}
                  onUpdate={onUpdate}
                  onCancel={leaveBrandFlow}
                  onCreated={handleBrandCreated}
                />
              </div>
            ) : (
              <>
                {currentStep === 0 && (
                  <>
                    <Step1NameCamera
                      wizardData={state.wizardData}
                      onUpdate={onUpdate}
                      onNext={handleNext}
                      onCancel={handleClose}
                      canProceed={canProceedToNext()}
                    />
                    <div
                      className="mt-4 space-y-2 border-t border-border pt-3"
                      data-testid="brand-source-option"
                    >
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        onClick={enterBrandFlow}
                      >
                        {t("cameraWizard.brand.entry")}
                      </Button>
                      <p className="text-xs text-muted-foreground">
                        {t("cameraWizard.brand.entryDescription")}
                      </p>
                    </div>
                  </>
                )}
                {currentStep === 1 && (
                  <Step2ProbeOrSnapshot
                    wizardData={state.wizardData}
                    onUpdate={onUpdate}
                    onNext={handleNext}
                    onBack={handleBack}
                    probeMode={state.wizardData.probeMode ?? true}
                  />
                )}
                {currentStep === 2 && (
                  <Step3StreamConfig
                    wizardData={state.wizardData}
                    onUpdate={onUpdate}
                    onBack={handleBack}
                    onNext={handleNext}
                    canProceed={canProceedToNext()}
                  />
                )}
                {currentStep === 3 && (
                  <Step4Validation
                    wizardData={state.wizardData}
                    onUpdate={onUpdate}
                    onSave={handleSave}
                    onBack={handleBack}
                    isLoading={isLoading}
                  />
                )}
              </>
            )}
          </div>
        </div>
      </DialogContent>
    </Dialog>
  );
}

type TranslateFn = ReturnType<typeof useTranslation>["t"];

function brandStepTitle(t: TranslateFn, step: number): string {
  switch (step) {
    case 0:
      return t("cameraWizard.brand.steps.provider");
    case 1:
      return t("cameraWizard.brand.steps.account");
    case 2:
      return t("cameraWizard.brand.steps.device");
    default:
      return t("cameraWizard.brand.steps.name");
  }
}

function capabilityLabel(t: TranslateFn, capability: BrandCapability): string {
  switch (capability) {
    case "discovery":
      return t("cameraWizard.brand.capabilities.discovery");
    case "live_stream":
      return t("cameraWizard.brand.capabilities.liveStream");
    case "event_clips":
      return t("cameraWizard.brand.capabilities.eventClips");
  }
}

function brandErrorMessage(error: unknown): string {
  const response = (
    error as {
      response?: { data?: { message?: string; detail?: string } };
      message?: string;
    }
  )?.response;

  return (
    response?.data?.message ||
    response?.data?.detail ||
    (error as Error)?.message ||
    ""
  );
}

/** A device the provider refuses to connect must never look connectable. */
function isDeviceSelectable(device: BrandDiscoveredDevice): boolean {
  return device.available && !device.bound_camera && !device.constraint_message;
}

function BrandConstraintList({
  title,
  items,
}: {
  title: string;
  items: string[];
}) {
  if (items.length === 0) {
    return null;
  }

  return (
    <div className="space-y-1">
      <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
        {title}
      </div>
      <ul className="list-disc space-y-1 pl-5 text-sm">
        {items.map((item, index) => (
          <li key={`${index}-${item}`}>{item}</li>
        ))}
      </ul>
    </div>
  );
}

type BrandWizardProps = {
  step: number;
  onStepChange: (step: number) => void;
  wizardData: Partial<WizardFormData>;
  onUpdate: (data: Partial<WizardFormData>) => void;
  onCancel: () => void;
  onCreated: (camera: string) => void;
};

function BrandCameraWizard({
  step,
  onStepChange,
  wizardData,
  onUpdate,
  onCancel,
  onCreated,
}: BrandWizardProps) {
  const { t } = useTranslation(["views/settings"]);

  const [providers, setProviders] = useState<BrandProvider[]>([]);
  const [providersLoading, setProvidersLoading] = useState(false);
  const [providersError, setProvidersError] = useState<string | null>(null);
  const [accounts, setAccounts] = useState<BrandAccount[]>([]);
  const [accountSaving, setAccountSaving] = useState(false);
  const [accountError, setAccountError] = useState<string | null>(null);
  const [accountWarning, setAccountWarning] = useState<string | null>(null);
  const [devicesLoading, setDevicesLoading] = useState(false);
  const [discoveryError, setDiscoveryError] = useState<string | null>(null);
  const [creating, setCreating] = useState(false);
  const [createError, setCreateError] = useState<string | null>(null);
  const [showSecrets, setShowSecrets] = useState(false);

  const providerId = wizardData.brandProviderId ?? "";
  const accountMode = wizardData.brandAccountMode ?? "new";
  const accountId = wizardData.brandAccountId ?? "";
  const credentials = useMemo(
    () => wizardData.brandCredentials ?? {},
    [wizardData.brandCredentials],
  );
  const devices = useMemo(
    () => wizardData.brandDevices ?? [],
    [wizardData.brandDevices],
  );
  const deviceId = wizardData.brandDeviceId ?? "";
  const cameraName = wizardData.cameraName ?? "";

  const provider = useMemo(
    () => providers.find((item) => item.id === providerId),
    [providers, providerId],
  );
  const providerAccounts = useMemo(
    () => accounts.filter((item) => item.provider === providerId),
    [accounts, providerId],
  );
  const existingAccount = useMemo(
    () =>
      accountMode === "existing"
        ? providerAccounts.find((item) => item.id === accountId)
        : undefined,
    [accountMode, accountId, providerAccounts],
  );
  const selectedDevice = useMemo(
    () => devices.find((item) => item.device_id === deviceId),
    [devices, deviceId],
  );

  const isFieldSaved = useCallback(
    (name: string) =>
      !!existingAccount &&
      Object.prototype.hasOwnProperty.call(existingAccount.credentials, name),
    [existingAccount],
  );

  const loadProviders = useCallback(async () => {
    setProvidersLoading(true);
    setProvidersError(null);

    try {
      setProviders(await fetchBrandProviders());
    } catch (error) {
      setProviders([]);
      setProvidersError(
        brandErrorMessage(error) || t("cameraWizard.brand.provider.loadError"),
      );
    } finally {
      setProvidersLoading(false);
    }
  }, [t]);

  const loadAccounts = useCallback(async () => {
    try {
      setAccounts(await fetchBrandAccounts());
    } catch {
      setAccounts([]);
    }
  }, []);

  const runDiscovery = useCallback(async () => {
    if (!accountId) {
      return;
    }

    setDevicesLoading(true);
    setDiscoveryError(null);

    try {
      const result = await discoverBrandDevices(accountId);
      onUpdate({ brandDevices: result.devices });
    } catch (error) {
      // a failed discovery must never leave a stale device list behind
      onUpdate({ brandDevices: [] });
      setDiscoveryError(
        brandErrorMessage(error) ||
          t("cameraWizard.brand.device.discoveryError"),
      );
    } finally {
      setDevicesLoading(false);
    }
  }, [accountId, onUpdate, t]);

  useEffect(() => {
    if (step === 0) {
      void loadProviders();
    }
  }, [step, loadProviders]);

  useEffect(() => {
    if (step === 1) {
      void loadAccounts();
    }
  }, [step, loadAccounts]);

  useEffect(() => {
    if (step === 2) {
      void runDiscovery();
    }
  }, [step, runDiscovery]);

  // credentials are masked again whenever the credentials step is left
  useEffect(() => {
    if (step !== 1) {
      setShowSecrets(false);
    }
  }, [step]);

  const submitAccount = useCallback(async () => {
    if (!provider) {
      return;
    }

    const id = accountId.trim();
    if (!id) {
      setAccountError(t("cameraWizard.brand.account.idRequired"));
      return;
    }

    const missing = provider.credential_fields.find(
      (field) =>
        field.required && !credentials[field.name] && !isFieldSaved(field.name),
    );
    if (missing) {
      setAccountError(
        t("cameraWizard.brand.account.fieldRequired", {
          field: missing.title || missing.name,
        }),
      );
      return;
    }

    const body: Record<string, string> = {};
    for (const field of provider.credential_fields) {
      const typed = credentials[field.name] ?? "";
      if (typed) {
        body[field.name] = typed;
      } else if (isFieldSaved(field.name)) {
        // an untouched saved field keeps its saved value
        body[field.name] = BRAND_SAVED_CREDENTIAL;
      }
    }

    const typedSomething = provider.credential_fields.some(
      (field) => !!credentials[field.name],
    );

    setAccountError(null);
    setAccountWarning(null);

    if (accountMode === "new" || typedSomething) {
      setAccountSaving(true);
      try {
        const result = await saveBrandAccount(id, {
          provider: provider.id,
          credentials: body,
        });
        if (result.failed_cameras?.length) {
          setAccountWarning(
            t("cameraWizard.brand.account.refreshWarning", {
              cameras: result.failed_cameras
                .map((item) => item.camera)
                .join(", "),
            }),
          );
        }
      } catch (error) {
        setAccountError(
          brandErrorMessage(error) || t("cameraWizard.brand.account.saveError"),
        );
        return;
      } finally {
        setAccountSaving(false);
      }
    }

    onUpdate({ brandAccountId: id });
    onStepChange(2);
  }, [
    accountId,
    accountMode,
    credentials,
    isFieldSaved,
    onStepChange,
    onUpdate,
    provider,
    t,
  ]);

  const submitCreate = useCallback(async () => {
    if (!provider || !selectedDevice) {
      return;
    }

    const trimmed = cameraName.trim();
    if (!trimmed) {
      setCreateError(t("cameraWizard.brand.name.required"));
      return;
    }
    if (trimmed.length > 64) {
      setCreateError(t("cameraWizard.brand.name.tooLong"));
      return;
    }

    const { finalCameraName } = processCameraName(trimmed);

    setCreating(true);
    setCreateError(null);

    try {
      const result = await createBrandCamera({
        name: finalCameraName,
        account: accountId,
        device_id: selectedDevice.device_id,
      });
      onCreated(result.camera.camera);
    } catch (error) {
      // everything the user entered stays in the wizard
      setCreateError(
        brandErrorMessage(error) || t("cameraWizard.brand.name.createError"),
      );
    } finally {
      setCreating(false);
    }
  }, [accountId, cameraName, onCreated, provider, selectedDevice, t]);

  const finalCameraName = cameraName.trim()
    ? processCameraName(cameraName.trim()).finalCameraName
    : "";

  const handleContinue = useCallback(() => {
    if (step === 0) {
      if (provider) {
        onStepChange(1);
      }
      return;
    }

    if (step === 1) {
      void submitAccount();
      return;
    }

    if (step === 2 && selectedDevice && isDeviceSelectable(selectedDevice)) {
      onStepChange(3);
    }
  }, [onStepChange, provider, selectedDevice, step, submitAccount]);

  const canContinue =
    step === 0
      ? !!provider
      : step === 1
        ? !accountSaving
        : !!selectedDevice && isDeviceSelectable(selectedDevice);

  if (step > 0 && !provider) {
    return (
      <div className="space-y-3">
        <div className="text-sm text-danger" role="alert">
          {t("cameraWizard.brand.provider.missing")}
        </div>
        <Button type="button" variant="outline" onClick={() => onStepChange(0)}>
          {t("button.back", { ns: "common" })}
        </Button>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {step === 0 && (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            {t("cameraWizard.brand.provider.description")}
          </p>

          {providersLoading && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <ActivityIndicator className="size-4" />
              {t("cameraWizard.brand.provider.loading")}
            </div>
          )}

          {providersError && (
            <div className="space-y-2 text-sm">
              <div className="text-danger" role="alert">
                {providersError}
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void loadProviders()}
              >
                {t("button.retry", { ns: "common" })}
              </Button>
            </div>
          )}

          {!providersLoading && !providersError && providers.length === 0 && (
            <div
              className="rounded-md border border-dashed p-4 text-sm text-muted-foreground"
              data-testid="brand-provider-empty"
            >
              {t("cameraWizard.brand.provider.empty")}
            </div>
          )}

          {providers.length > 0 && (
            <RadioGroup
              value={providerId}
              onValueChange={(value) =>
                onUpdate({
                  brandProviderId: value,
                  brandAccountId: "",
                  brandCredentials: {},
                  brandDevices: [],
                  brandDeviceId: "",
                })
              }
              data-testid="brand-provider-list"
            >
              {providers.map((item) => (
                <div
                  key={item.id}
                  className="flex items-center space-x-2"
                  data-testid={`brand-provider-${item.id}`}
                >
                  <RadioGroupItem
                    value={item.id}
                    id={`brand-provider-option-${item.id}`}
                  />
                  <Label
                    htmlFor={`brand-provider-option-${item.id}`}
                    className="cursor-pointer text-sm"
                  >
                    {item.display_name}
                  </Label>
                </div>
              ))}
            </RadioGroup>
          )}

          {provider && (
            <div
              className="space-y-3 rounded-md border border-border p-3 text-sm"
              data-testid="brand-provider-details"
            >
              <div className="space-y-1">
                <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                  {t("cameraWizard.brand.provider.capabilities")}
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {BRAND_CAPABILITIES.map((capability) => {
                    const declared = provider.capabilities.includes(capability);
                    return (
                      <Badge
                        key={capability}
                        variant={declared ? "outline" : "secondary"}
                        data-testid={`brand-capability-${capability}`}
                      >
                        {capabilityLabel(t, capability)}
                        {declared
                          ? ""
                          : ` · ${t("cameraWizard.brand.provider.notSupported")}`}
                      </Badge>
                    );
                  })}
                </div>
                {BRAND_CAPABILITIES.filter(
                  (capability) => !provider.capabilities.includes(capability),
                ).map((capability) => (
                  <p
                    key={capability}
                    className="text-xs text-danger"
                    data-testid={`brand-capability-reason-${capability}`}
                  >
                    {provider.unsupported_capabilities?.[capability] ||
                      t("cameraWizard.brand.provider.notSupportedReason", {
                        capability: capabilityLabel(t, capability),
                      })}
                  </p>
                ))}
              </div>

              <div className="space-y-1">
                <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                  {t("cameraWizard.brand.provider.discoveryScope")}
                </div>
                <p>
                  {provider.discovery_scope === "lan"
                    ? t("cameraWizard.brand.provider.scopeLan")
                    : t("cameraWizard.brand.provider.scopeAccount")}
                </p>
              </div>

              <BrandConstraintList
                title={t("cameraWizard.brand.provider.supportedModels")}
                items={provider.constraints.supported_models ?? []}
              />

              {!!provider.constraints.required_firmware && (
                <div className="space-y-1">
                  <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                    {t("cameraWizard.brand.provider.requiredFirmware")}
                  </div>
                  <p>{provider.constraints.required_firmware}</p>
                </div>
              )}

              <BrandConstraintList
                title={t("cameraWizard.brand.provider.networkRequirements")}
                items={provider.constraints.network_requirements ?? []}
              />

              <BrandConstraintList
                title={t("cameraWizard.brand.provider.capabilityGaps")}
                items={provider.constraints.capability_gaps ?? []}
              />

              <BrandConstraintList
                title={t("cameraWizard.brand.provider.knownLimitations")}
                items={provider.constraints.known_limitations ?? []}
              />

              {provider.constraints.stream_source_ttl_seconds != null && (
                <p className="text-xs text-muted-foreground">
                  {t("cameraWizard.brand.provider.streamTtl", {
                    seconds: provider.constraints.stream_source_ttl_seconds,
                  })}
                </p>
              )}

              <div className="space-y-1">
                <div className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
                  {t("cameraWizard.brand.provider.interface")}
                </div>
                <p>{provider.interface.documentation}</p>
                <BrandConstraintList
                  title={t("cameraWizard.brand.provider.endpoints")}
                  items={provider.interface.endpoints ?? []}
                />
              </div>
            </div>
          )}
        </div>
      )}

      {step === 1 && provider && (
        <div className="space-y-4">
          {providerAccounts.length > 0 && (
            <div className="space-y-2">
              <Label>{t("cameraWizard.brand.account.mode")}</Label>
              <RadioGroup
                value={accountMode}
                onValueChange={(value) =>
                  onUpdate({
                    brandAccountMode: value as BrandAccountMode,
                    brandAccountId: "",
                    brandCredentials: {},
                  })
                }
                data-testid="brand-account-mode"
              >
                <div className="flex items-center space-x-2">
                  <RadioGroupItem value="new" id="brand-account-mode-new" />
                  <Label
                    htmlFor="brand-account-mode-new"
                    className="cursor-pointer text-sm"
                  >
                    {t("cameraWizard.brand.account.modeNew")}
                  </Label>
                </div>
                <div className="flex items-center space-x-2">
                  <RadioGroupItem
                    value="existing"
                    id="brand-account-mode-existing"
                  />
                  <Label
                    htmlFor="brand-account-mode-existing"
                    className="cursor-pointer text-sm"
                  >
                    {t("cameraWizard.brand.account.modeExisting")}
                  </Label>
                </div>
              </RadioGroup>
            </div>
          )}

          {accountMode === "existing" ? (
            <div className="space-y-1">
              <Label htmlFor="brand-account-select">
                {t("cameraWizard.brand.account.saved")}
              </Label>
              <Select
                value={accountId}
                onValueChange={(value) =>
                  onUpdate({ brandAccountId: value, brandCredentials: {} })
                }
              >
                <SelectTrigger id="brand-account-select">
                  <SelectValue
                    placeholder={t("cameraWizard.brand.account.selectSaved")}
                  />
                </SelectTrigger>
                <SelectContent>
                  {providerAccounts.map((account) => (
                    <SelectItem key={account.id} value={account.id}>
                      {account.id}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          ) : (
            <div className="space-y-1">
              <Label htmlFor="brand-account-id">
                {t("cameraWizard.brand.account.id")}
              </Label>
              <Input
                id="brand-account-id"
                className="h-8"
                value={accountId}
                placeholder={t("cameraWizard.brand.account.idPlaceholder")}
                onChange={(event) =>
                  onUpdate({ brandAccountId: event.target.value })
                }
              />
              <p className="text-xs text-muted-foreground">
                {t("cameraWizard.brand.account.idHint")}
              </p>
            </div>
          )}

          <div className="space-y-3">
            <div className="flex items-center justify-between gap-2">
              <Label>{t("cameraWizard.brand.account.credentials")}</Label>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setShowSecrets((current) => !current)}
              >
                {showSecrets ? (
                  <LuEyeOff className="mr-1 size-3.5" />
                ) : (
                  <LuEye className="mr-1 size-3.5" />
                )}
                {showSecrets
                  ? t("cameraWizard.brand.account.hideCredentials")
                  : t("cameraWizard.brand.account.showCredentials")}
              </Button>
            </div>

            {provider.credential_fields.map((field) => {
              const saved = isFieldSaved(field.name);
              const masked =
                field.kind === "password" || field.kind === "token";
              return (
                <div key={field.name} className="space-y-1">
                  <Label htmlFor={`brand-credential-${field.name}`}>
                    {field.title || field.name}
                    {field.required ? " *" : ""}
                  </Label>
                  <Input
                    id={`brand-credential-${field.name}`}
                    className="h-8"
                    type={masked && !showSecrets ? "password" : "text"}
                    value={credentials[field.name] ?? ""}
                    placeholder={
                      saved
                        ? t("cameraWizard.brand.account.savedPlaceholder")
                        : undefined
                    }
                    onChange={(event) =>
                      onUpdate({
                        brandCredentials: {
                          ...credentials,
                          [field.name]: event.target.value,
                        },
                      })
                    }
                  />
                  {field.description && (
                    <p className="text-xs text-muted-foreground">
                      {field.description}
                    </p>
                  )}
                  {saved && (
                    <p className="text-xs text-muted-foreground">
                      {t("cameraWizard.brand.account.savedHint")}
                    </p>
                  )}
                </div>
              );
            })}
          </div>

          {accountError && (
            <div className="text-sm text-danger" role="alert">
              {accountError}
            </div>
          )}
          {accountWarning && (
            <div className="flex items-start gap-2 rounded-md border border-selected/40 bg-selected/10 p-3 text-sm">
              <LuInfo className="mt-0.5 size-4 shrink-0 text-selected" />
              <span>{accountWarning}</span>
            </div>
          )}
        </div>
      )}

      {step === 2 && (
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            {t("cameraWizard.brand.device.description", {
              account: accountId,
            })}
          </p>

          {devicesLoading && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <ActivityIndicator className="size-4" />
              {t("cameraWizard.brand.device.discovering")}
            </div>
          )}

          {discoveryError && (
            <div className="space-y-2 text-sm">
              <div className="text-danger" role="alert">
                {discoveryError}
              </div>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void runDiscovery()}
              >
                {t("button.retry", { ns: "common" })}
              </Button>
            </div>
          )}

          {!devicesLoading && !discoveryError && devices.length === 0 && (
            <div
              className="rounded-md border border-dashed p-4 text-sm text-muted-foreground"
              data-testid="brand-device-empty"
            >
              {t("cameraWizard.brand.device.empty")}
            </div>
          )}

          {devices.length > 0 && (
            <RadioGroup
              value={deviceId}
              onValueChange={(value) => onUpdate({ brandDeviceId: value })}
              data-testid="brand-device-list"
            >
              {devices.map((device) => {
                const selectable = isDeviceSelectable(device);
                return (
                  <div
                    key={device.device_id}
                    className="space-y-1"
                    data-testid={`brand-device-${device.device_id}`}
                  >
                    <div className="flex flex-wrap items-center gap-2">
                      <RadioGroupItem
                        value={device.device_id}
                        id={`brand-device-option-${device.device_id}`}
                        disabled={!selectable}
                      />
                      <Label
                        htmlFor={`brand-device-option-${device.device_id}`}
                        className="cursor-pointer text-sm"
                      >
                        {device.name || device.device_id}
                      </Label>
                      <Badge variant={device.online ? "outline" : "secondary"}>
                        {device.online
                          ? t("cameraWizard.brand.device.online")
                          : t("cameraWizard.brand.device.offline")}
                      </Badge>
                    </div>
                    <div className="pl-6 text-xs text-muted-foreground">
                      {device.device_id}
                    </div>
                    {!selectable && (
                      <p className="pl-6 text-xs text-danger">
                        {device.constraint_message ||
                          (device.bound_camera
                            ? t("cameraWizard.brand.device.boundTo", {
                                camera: device.bound_camera,
                              })
                            : t("cameraWizard.brand.device.unavailable"))}
                      </p>
                    )}
                  </div>
                );
              })}
            </RadioGroup>
          )}
        </div>
      )}

      {step === 3 && (
        <div className="space-y-4">
          <div className="space-y-1">
            <Label htmlFor="brand-camera-name">
              {t("cameraWizard.brand.name.label")}
            </Label>
            <Input
              id="brand-camera-name"
              className="h-8"
              value={cameraName}
              placeholder={t("cameraWizard.brand.name.placeholder")}
              onChange={(event) => onUpdate({ cameraName: event.target.value })}
            />
            {finalCameraName && (
              <p className="text-xs text-muted-foreground">
                {t("cameraWizard.brand.name.finalName", {
                  name: finalCameraName,
                })}
              </p>
            )}
          </div>

          <div
            className="space-y-1 rounded-md border border-border p-3 text-sm"
            data-testid="brand-summary"
          >
            <div>
              {t("cameraWizard.brand.name.summaryProvider", {
                provider: provider?.display_name ?? "",
              })}
            </div>
            <div>
              {t("cameraWizard.brand.name.summaryAccount", {
                account: accountId,
              })}
            </div>
            <div>
              {t("cameraWizard.brand.name.summaryDevice", {
                device: selectedDevice?.name || selectedDevice?.device_id || "",
              })}
            </div>
          </div>

          {createError && (
            <div className="text-sm text-danger" role="alert">
              {createError}
            </div>
          )}
        </div>
      )}

      <div className="flex flex-col-reverse gap-2 pt-3 sm:flex-row sm:justify-end">
        <Button
          type="button"
          variant="ghost"
          onClick={() => {
            if (step === 0) {
              onCancel();
              return;
            }
            onStepChange(step - 1);
          }}
          disabled={accountSaving || creating}
        >
          {step === 0
            ? t("button.cancel", { ns: "common" })
            : t("button.back", { ns: "common" })}
        </Button>
        {step < 3 ? (
          <Button
            type="button"
            variant="select"
            onClick={handleContinue}
            disabled={!canContinue}
          >
            {accountSaving ? (
              <ActivityIndicator className="mr-2 size-4" />
            ) : null}
            {t("button.continue", { ns: "common" })}
          </Button>
        ) : (
          <Button
            type="button"
            variant="select"
            onClick={() => void submitCreate()}
            disabled={creating || !selectedDevice}
          >
            {creating ? <ActivityIndicator className="mr-2 size-4" /> : null}
            {t("cameraWizard.brand.name.create")}
          </Button>
        )}
      </div>
    </div>
  );
}
