// Field Override Marker - shows whether a camera field overrides the global
// default and lets a single field be restored to it
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { cn } from "@/lib/utils";
import { useTranslation } from "react-i18next";
import type { FieldOverrideStatus } from "@/types/configForm";

type FieldOverrideMarkerProps = {
  status: FieldOverrideStatus;
  onRestore: () => void;
  disabled?: boolean;
};

export function FieldOverrideMarker({
  status,
  onRestore,
  disabled,
}: FieldOverrideMarkerProps) {
  const { t } = useTranslation("views/settings");
  const isFieldOverridden = status.isOverridden;

  return (
    <span className="inline-flex items-center gap-1">
      <Badge
        variant={isFieldOverridden ? "secondary" : "outline"}
        className={cn(
          "text-xs font-normal",
          isFieldOverridden
            ? "border-2 border-selected text-primary-variant"
            : "text-muted-foreground",
        )}
      >
        {t(
          isFieldOverridden
            ? "configForm.fieldOverride.overridden"
            : "configForm.fieldOverride.inherited",
        )}
      </Badge>
      {isFieldOverridden && (
        <Button
          type="button"
          variant="ghost"
          size="sm"
          className="h-6 px-2 text-xs"
          disabled={disabled}
          onClick={onRestore}
        >
          {t("configForm.fieldOverride.restore")}
        </Button>
      )}
    </span>
  );
}
