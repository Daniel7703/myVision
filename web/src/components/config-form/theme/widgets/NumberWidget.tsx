// Number Widget - Input with number type
import type { WidgetProps } from "@rjsf/utils";
import { Input } from "@/components/ui/input";
import { getSizedFieldClassName } from "../utils";

export function NumberWidget(props: WidgetProps) {
  const {
    id,
    value,
    disabled,
    readonly,
    onChange,
    onBlur,
    onFocus,
    schema,
    options,
  } = props;

  const handleChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const val = e.target.value;
    if (val === "") {
      onChange(undefined);
    } else {
      const num =
        schema.type === "integer" ? parseInt(val, 10) : parseFloat(val);
      onChange(isNaN(num) ? undefined : num);
    }
  };

  const fieldClassName = getSizedFieldClassName(options, "xs");
  const step =
    typeof options.step === "number"
      ? options.step
      : schema.type === "integer"
        ? 1
        : 0.1;

  return (
    <Input
      id={id}
      className={fieldClassName}
      type="number"
      value={value ?? ""}
      disabled={disabled || readonly}
      min={schema.minimum}
      max={schema.maximum}
      step={step}
      onChange={handleChange}
      onBlur={(e) => onBlur(id, e.target.value)}
      onFocus={(e) => onFocus(id, e.target.value)}
      aria-label={schema.title}
    />
  );
}
